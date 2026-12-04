/**
 * The lab's tests and prices (plan WEB A18; LAB_ADMIN — the page table and the API both say so). Routes:
 * backend/app/catalogue/router.py — GET /members/me/tests, PUT /members/me/tests/{code} (idempotent, no key),
 * POST …/{code}/withdraw, POST /members/me/tests/bulk (all or nothing; Idempotency-Key per intent). Prices are typed in
 * rupees and sent as integer paise by string arithmetic (format/money.ts) — `PricePaise` is a strict int ≥ 1 and
 * ≤ 1,00,00,000 paise (app/catalogue/models.py PRICE_MAX_PAISE); own codes follow LAB_CODE_PATTERN.
 * The list is shown in the server's order.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { parseRupeesToPaise } from '../../format/money';
import { LT } from '../../text/lab';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { IndiaTime } from '../../ui/IndiaTime';
import { Money } from '../../ui/Money';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useIntentKey } from '../../ui/intent';
import { messageOf, useWrite } from '../../ui/useWrite';

const T = LT.tests;
type Offer = Schemas['LabTestOut'];
const PRICE_MAX_PAISE = 10_000_000;
const LAB_CODE = /^[A-Za-z0-9._/-]{1,40}$/;
const BULK_MAX = 500;

/** Rupees typed by a person → paise within the API's range, or null. */
export function priceToPaise(text: string): number | null {
  try {
    const p = parseRupeesToPaise(text.trim());
    return p >= 1 && p <= PRICE_MAX_PAISE ? p : null;
  } catch {
    return null;
  }
}

/** "CODE,price[,own code]" lines → the bulk body, or every line's problem (nothing is sent unless every line is good).
 *  Web review r2 (Z-11): a line without an own code keeps the code already stored (`stored`) — each item is a replace.
 *  Round 3 (API3-2): `stored` holds ACTIVE offers' codes only (a withdrawn offer's old code may belong to another test
 *  now), and a kept code is dropped when another line of the same upload gives that code to its test (a move). */
export function parseBulk(text: string, known: ReadonlySet<string>, stored: ReadonlyMap<string, string> = new Map()):
  { items: Schemas['LabTestBulkItem'][]; errors: string[] } {
  const lines = text.split('\n').map((l, i) => ({ n: i + 1, text: l.trim() })).filter((l) => l.text !== '');
  const items: Schemas['LabTestBulkItem'][] = [];
  const errors: string[] = [];
  if (lines.length === 0) return { items, errors: [T.errors.bulkEmpty] };
  if (lines.length > BULK_MAX) return { items, errors: [T.errors.bulkTooMany] };
  const seen = new Set<string>();
  // API3-2: the own codes this upload gives explicitly — a stored code another line claims is not kept.
  const claimed = new Set(lines.map(({ text: line }) => line.split(',').map((p) => p.trim())[2]).filter((c): c is string => Boolean(c)));
  for (const { n, text: line } of lines) {
    const parts = line.split(',').map((p) => p.trim());
    const [rawCode, price, own] = parts;
    if (parts.length < 2 || parts.length > 3 || !rawCode || !price) {
      errors.push(T.errors.bulkLine(n, T.errors.bulkShape));
      continue;
    }
    const code = rawCode.toUpperCase();
    if (!known.has(code)) { errors.push(T.errors.bulkLine(n, T.errors.bulkUnknown(rawCode))); continue; }
    if (seen.has(code)) { errors.push(T.errors.bulkLine(n, T.errors.bulkTwice(rawCode))); continue; }
    seen.add(code);
    const paise = priceToPaise(price);
    if (paise === null) { errors.push(T.errors.bulkLine(n, T.errors.bulkPrice)); continue; }
    if (own !== undefined && own !== '' && !LAB_CODE.test(own)) {
      errors.push(T.errors.bulkLine(n, T.errors.bulkLabCode));
      continue;
    }
    const kept = stored.get(code);
    const keep = own || (kept && !claimed.has(kept) ? kept : undefined);
    items.push(keep ? { code, price_paise: paise, lab_code: keep } : { code, price_paise: paise });
  }
  return { items, errors };
}

function OfferRow({ offer, onSaved, onWithdraw, saved }: {
  offer: Offer; onSaved: (said: string) => void; onWithdraw: (o: Offer) => void;
  /** "Saved: …" for this row, kept by the page through the list's re-read (UX2-19). */
  saved: string | null;
}) {
  const [price, setPrice] = useState(offer.price_rupees);
  const [error, setError] = useState<string | null>(null);
  const write = useWrite();
  function save() {
    const paise = priceToPaise(price);
    setError(paise === null ? T.errors.price : null);
    if (paise === null) return;
    void write.run(async () => {
      // PUT is a replace: the lab's own code goes with the price, or it would be erased (Z-11, API2-5).
      const out = await api<Offer>('PUT', apiPath`/api/v1/members/me/tests/${offer.code}`,
        // API3-2: only an ACTIVE offer's code — a withdrawn offer's old code may be another test's now (409).
        { body: { price_paise: paise, ...(offer.active && offer.lab_code ? { lab_code: offer.lab_code } : {}) } });
      onSaved(T.saved(out.name, out.price_rupees));
    });
  }
  const state = offer.test_retired ? T.retired : offer.active ? T.offered : T.withdrawn;
  return (
    <tr>
      <td>{offer.name}</td>
      <td><code>{offer.code}</code></td>
      <td><Money paise={offer.price_paise} /></td>
      <td>{offer.lab_code ? <code>{offer.lab_code}</code> : null}</td>
      <td>{state}</td>
      <td><IndiaTime iso={offer.updated_at} /></td>
      <td>
        {offer.test_retired ? null : (
          <div className="row-actions">
            <label>{T.changePrice(offer.name)}{' '}
              <input inputMode="decimal" size={9} value={price} aria-invalid={Boolean(error)}
                onChange={(e) => setPrice(e.target.value)} />
            </label>{' '}
            <button type="button" disabled={write.busy} onClick={save}>{T.savePrice(offer.name)}</button>{' '}
            {offer.active ? <button type="button" onClick={() => onWithdraw(offer)}>{T.withdraw(offer.name)}</button> : null}
            {error ? <p className="field-error"><Icon name="alert" /> {error}</p> : null}
            <ErrorNotice error={write.error} />
            {saved ? <p role="status" className="notice tone-ok"><Icon name="check" /> {saved}</p> : null}
          </div>
        )}
      </td>
    </tr>
  );
}

function AddOne({ catalogue, onSaved }: { catalogue: Schemas['CatalogueTestOut'][]; onSaved: () => void }) {
  const [draft, setDraft] = useState({ code: '', price: '', labCode: '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState<string | null>(null);
  const write = useWrite();
  function submit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    const paise = priceToPaise(draft.price);
    if (!draft.code) found.code = T.errors.test;
    if (paise === null) found.price = T.errors.price;
    if (draft.labCode.trim() && !LAB_CODE.test(draft.labCode.trim())) found.labCode = T.errors.labCode;
    setErrors(found);
    setSaved(null);
    if (Object.keys(found).length > 0 || paise === null) return;
    const body = draft.labCode.trim() ? { price_paise: paise, lab_code: draft.labCode.trim() } : { price_paise: paise };
    void write.run(async () => {
      const out = await api<Offer>('PUT', apiPath`/api/v1/members/me/tests/${draft.code}`, { body });
      setSaved(T.saved(out.name, out.price_rupees));
      setDraft({ code: '', price: '', labCode: '' });
      onSaved();
    });
  }
  return (
    <form noValidate onSubmit={submit} onKeyDown={noImplicitSubmit} aria-labelledby="add-test">
      <h2 id="add-test">{T.addTitle}</h2>
      <Field label={T.chooseTest} required error={errors.code}>
        {(p) => (
          <select {...p} value={draft.code} onChange={(e) => setDraft({ ...draft, code: e.target.value })}>
            <option value="">{T.choose}</option>
            {catalogue.filter((t) => !t.retired).map((t) => <option key={t.code} value={t.code}>{t.name} ({t.code})</option>)}
          </select>
        )}
      </Field>
      <Field label={T.price} hint={T.priceHint} required error={errors.price}>
        {(p) => <input {...p} inputMode="decimal" value={draft.price} onChange={(e) => setDraft({ ...draft, price: e.target.value })} />}
      </Field>
      <Field label={T.labCode} hint={T.labCodeHint} error={errors.labCode}>
        {(p) => <input {...p} value={draft.labCode} onChange={(e) => setDraft({ ...draft, labCode: e.target.value })} />}
      </Field>
      <ErrorNotice error={write.error} />
      {saved ? <p role="status" className="notice tone-ok"><Icon name="check" /> {saved}</p> : null}
      <button type="submit" className="primary" disabled={write.busy}>{T.save}</button>
    </form>
  );
}

function Bulk({ known, stored, onSaved }: { known: ReadonlySet<string>; stored: ReadonlyMap<string, string>; onSaved: () => void }) {
  const [text, setText] = useState('');
  const [withdrawMissing, setWithdrawMissing] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  const [done, setDone] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();
  function submit(e: FormEvent) {
    e.preventDefault();
    setDone(null);
    const parsed = parseBulk(text, known, stored);
    setProblems(parsed.errors);
    if (parsed.errors.length > 0) return;
    const body: Schemas['LabTestBulk'] = { items: parsed.items, withdraw_missing: withdrawMissing };
    void write.run(async () => {
      const out = await intent.run(body, (idempotencyKey) => api<Schemas['LabTestBulkResult']>('POST',
        '/api/v1/members/me/tests/bulk', { body, idempotencyKey }));
      setDone(T.bulkDone(out));
      onSaved();
    });
  }
  const refused = write.error && write.error.status >= 400 && write.error.status < 500;
  return (
    <form noValidate onSubmit={submit} onKeyDown={noImplicitSubmit} aria-labelledby="bulk">
      <h2 id="bulk">{T.bulkTitle}</h2>
      <p className="hint">{T.bulkExplain}</p>
      <Field label={T.bulkText} hint={T.bulkKeepsCode} required
        error={problems.length === 0 ? null : problems.length === 1 ? problems[0] : T.errors.bulkSeveral}>
        {(p) => <textarea {...p} rows={6} value={text} onChange={(e) => setText(e.target.value)} />}
      </Field>
      {problems.length > 1 ? (
        <ul className="plain-list" aria-label={T.bulkText}>{problems.map((m) => <li key={m}>{m}</li>)}</ul>
      ) : null}
      <label className="block">
        <input type="checkbox" checked={withdrawMissing} onChange={(e) => setWithdrawMissing(e.target.checked)} />{' '}
        {T.bulkWithdraw}
      </label>
      {refused && write.error ? (
        <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{T.bulkRefused}{messageOf(write.error)}</p></div>
      ) : <ErrorNotice error={write.error} />}
      {done ? <p role="status" className="notice tone-ok"><Icon name="check" /> {done}</p> : null}
      <button type="submit" className="primary" disabled={write.busy}>{T.bulkSend}</button>
    </form>
  );
}

export default function LabTests({ title }: { title: string }) {
  const offers = useApi<Schemas['LabTestPage']>((signal) => api('GET', '/api/v1/members/me/tests', { signal }), [],
    { isEmpty: () => false });
  const catalogue = useApi<Schemas['CataloguePage']>((signal) => api('GET', '/api/v1/catalogue/tests', { signal }), [],
    { isEmpty: () => false });
  const [withdrawing, setWithdrawing] = useState<Offer | null>(null);
  const [rowSaved, setRowSaved] = useState<{ code: string; said: string } | null>(null);
  const stored = new Map((offers.data?.items ?? []).filter((o) => o.active && o.lab_code)
    .map((o) => [o.code, o.lab_code as string]));
  const act = useWrite();
  const known = new Set((catalogue.data?.items ?? []).filter((t) => !t.retired).map((t) => t.code));
  const anyPriced = (offers.data?.items ?? []).some((o) => o.active && !o.test_retired);

  function confirmWithdraw() {
    const target = withdrawing;
    if (!target) return;
    void act.run(async () => {
      await api('POST', apiPath`/api/v1/members/me/tests/${target.code}/withdraw`);
      setWithdrawing(null);
      offers.reload();
    });
  }

  return (
    <PageFrame title={title}>
      <p>{T.explain}</p>
      {offers.state === 'ready' && !anyPriced ? (
        <p role="status" className="notice tone-warning"><Icon name="alert" /> {T.noPrices}</p>
      ) : null}
      <StateView result={offers}>
        {(data) => (data.items.length === 0 ? <p>{T.none}</p> : (
          <div className="table-wrap"><table>
            <caption className="sr-only">{T.listCaption}</caption>
            <thead><tr>
              <th scope="col">{T.columns.test}</th><th scope="col">{T.columns.code}</th><th scope="col">{T.columns.price}</th>
              <th scope="col">{T.columns.labCode}</th><th scope="col">{T.columns.state}</th>
              <th scope="col">{T.columns.updated}</th><th scope="col">{T.columns.actions}</th>
            </tr></thead>
            <tbody>
              {data.items.map((o) => (
                <OfferRow key={`${o.code}-${o.updated_at}-${o.price_paise}`} offer={o}
                  saved={rowSaved?.code === o.code ? rowSaved.said : null}
                  onSaved={(said) => { setRowSaved({ code: o.code, said }); offers.reload(); }}
                  onWithdraw={(x) => { act.setError(null); setWithdrawing(x); }} />
              ))}
            </tbody>
          </table></div>
        ))}
      </StateView>
      <StateView result={catalogue}>
        {(data) => (
          <>
            <AddOne catalogue={data.items} onSaved={offers.reload} />
            <Bulk known={known} stored={stored} onSaved={offers.reload} />
          </>
        )}
      </StateView>
      <ConfirmDialog open={withdrawing !== null} danger title={T.withdrawTitle} confirmLabel={T.withdrawConfirm}
        busy={act.busy} onConfirm={confirmWithdraw} onCancel={() => setWithdrawing(null)} error={act.error}>
        <p><strong>{withdrawing?.name}</strong> (<code>{withdrawing?.code}</code>)</p>
        <p>{T.withdrawBody}</p>
      </ConfirmDialog>
    </PageFrame>
  );
}
