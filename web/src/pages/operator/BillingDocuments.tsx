/**
 * The operator's billing documents (plan WEB A25a; backend/app/billing/router_admin.py): price lists (read-only),
 * issue runs (each lab-month's result; BILLING_STARTS_LATER said as skipped; PER_ORDER_FEE_NOT_ALLOWED offers the
 * re-issue with the order fee at ₹0), statements and their detail (tax heads, place of supply, reverse charge, credit
 * notes with round-off), waivers, and a lab's plan by whole months. Money arrives in integer paise; typed rupees are
 * parsed to paise by string arithmetic (format/money.ts). Money writes carry one Idempotency-Key per intent.
 */
import { useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { api } from '../../api/client';
import { apiPath, isUuid, withQuery } from '../../api/path';
import { formatPaise, parseRupeesToPaise } from '../../format/money';
import { formatDateOnly } from '../../format/time';
import { paiseInWords } from '../../format/words';
import { OT, type Op } from '../../text/operator';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { useIntentKey } from '../../ui/intent';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { Dues } from './BillingMoney';
import { useLostAnswer } from '../../ui/lostAnswer';

const B = OT.billing;
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;
const WAIVER_REASONS = Object.keys(B.waiveReasons) as Op['WaiverReason'][];
const PLANS = Object.keys(B.plans) as Op['LabPlan'][];

/** "2027-01" → "Jan 2027" (a month never passes through a Date). */
export function monthText(m: string): string {
  const d = formatDateOnly(`${m}-01`);
  return d.split(' ').slice(1).join(' ') || m;
}

function PriceLists() {
  const read = useApi<Op['PriceListsOut']>((signal) => api('GET', '/api/v1/admin/billing/price-lists', { signal }), []);
  const c = B.plCols;
  return (
    <section aria-labelledby="price-lists">
      <h2 id="price-lists">{B.priceLists}</h2>
      <p className="hint">{B.priceListsHint}</p>
      <StateView result={read}>
        {(data) => (
          <div className="table-wrap"><table>
            <thead><tr>{[c.version, c.from, c.standard, c.api, c.order, c.apiOrder, c.abha, c.gst, c.sac, c.fee]
              .map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
            <tbody>{data.items.map((p) => (
              <tr key={p.price_list_version}>
                <td>v{p.price_list_version}</td><td>{monthText(p.effective_from)}</td>
                <td>{formatPaise(p.standard_monthly_paise)}</td><td>{formatPaise(p.api_monthly_paise)}</td>
                <td>{formatPaise(p.order_completed_paise)}</td><td>{formatPaise(p.api_order_paise)}</td>
                <td>{formatPaise(p.abha_report_paise)}</td><td>{B.gst(p.gst_rate_bp)}</td><td className="mono">{p.sac_code}</td>
                <td>{p.per_order_fee_enabled ? B.feeOn : B.feeOff}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </StateView>
    </section>
  );
}

type IssueBody = Partial<Op['IssueIn']> & { through: string };

function IssueRun({ onIssued }: { onIssued(): void }) {
  const [through, setThrough] = useState('');
  const [labId, setLabId] = useState('');
  const [labError, setLabError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [asking, setAsking] = useState<IssueBody | null>(null);
  const [results, setResults] = useState<Op['IssueResultOut'][] | null>(null);
  const write = useWrite();

  function issue() {
    const body = asking;
    if (!body) return;
    void write.run(async () => {
      const out = await api<Op['IssueResultsOut']>('POST', '/api/v1/admin/billing/statements/issue', { body });
      setAsking(null);
      setResults(out.results);
      onIssued();
    });
  }

  /** Every issue run asks first, restating its scope (web review r1, UX-11): numbered tax documents cannot be undone. */
  function ask(body: IssueBody) {
    write.setError(null);
    setAsking(body);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!MONTH.test(through)) return;
    if (labId.trim() && !isUuid(labId.trim())) { setLabError(B.labIdInvalid); return; }
    setLabError(null);
    ask({ through, ...(labId.trim() ? { lab_id: labId.trim() } : {}), ...(open ? { allow_open_month: true } : {}) });
  }

  return (
    <section aria-labelledby="issue">
      <h2 id="issue">{B.issueTitle}</h2>
      <p className="hint">{B.issueHint}</p>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={B.through} required>
          {(p) => <input {...p} type="month" value={through} onChange={(e) => setThrough(e.target.value)} />}
        </Field>
        <Field label={B.labId} error={labError}>
          {(p) => <input {...p} value={labId} className="mono" onChange={(e) => setLabId(e.target.value)} />}
        </Field>
        <label className="block"><input type="checkbox" checked={open} onChange={(e) => setOpen(e.target.checked)} /> {B.openMonth}</label>
        <button type="submit" className="primary" disabled={write.busy || !MONTH.test(through)}>{B.issue}</button>
      </form>
      {asking ? null : <ErrorNotice error={write.error} />}
      {results ? (
        <div className="table-wrap">
          <table aria-label={B.results}>
            <thead><tr><th scope="col">{B.rCols.lab}</th><th scope="col">{B.rCols.month}</th><th scope="col">{B.rCols.result}</th></tr></thead>
            <tbody>{results.map((r) => (
              <tr key={`${r.lab_id}-${r.billing_month}`}>
                <td><Link className="mono" to={`/operator/billing/labs/${r.lab_id}`}>{r.lab_id}</Link></td>
                <td>{monthText(r.billing_month)}</td>
                <td>
                  {r.error ? <><Icon name="alert" /> {B.errors[r.error] ?? r.error}</>
                    : r.skipped ? (B.skipped[r.skipped] ?? r.skipped)
                      : r.already_issued ? B.already : <><Icon name="check" /> {B.issued}</>}
                  {r.error === 'PER_ORDER_FEE_NOT_ALLOWED' ? (
                    <> <button type="button" disabled={write.busy}
                      onClick={() => ask({ through: r.billing_month, lab_id: r.lab_id, order_fee_zero: true })}>{B.reissueZero}</button></>
                  ) : null}
                </td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      ) : null}
      <ConfirmDialog open={asking !== null} busy={write.busy} onConfirm={issue} onCancel={() => setAsking(null)}
        title={asking?.order_fee_zero ? B.reissueConfirmTitle : B.issueConfirmTitle} confirmLabel={B.issueConfirm}
        error={write.error}>
        {asking?.order_fee_zero ? <p>{B.reissueConfirmBody(asking.lab_id ?? '', monthText(asking.through))}</p> : asking ? (
          <ul className="plain-list">
            <li><strong>{asking.lab_id ? B.issueScopeLab(asking.lab_id) : B.issueScopeAll}</strong></li>
            <li>{B.issueScopeMonths(monthText(asking.through))}</li>
            {asking.allow_open_month ? <li><Icon name="alert" /> {B.issueScopeOpen}</li> : null}
          </ul>
        ) : null}
        <p>{B.issueConfirmBody}</p>
      </ConfirmDialog>
    </section>
  );
}

/** What can still be waived on a document: its total less every credit note already issued against it (API-24). */
export function waivable(s: Op['StatementOut']): number {
  return Math.max(0, s.total_paise - s.credit_notes.reduce((n, c) => n + c.total_paise, 0));
}

function Waive({ statement, onDone }: { statement: Op['StatementOut']; onDone(): void }) {
  const [amount, setAmount] = useState('');
  const [reason, setReason] = useState<Op['WaiverReason'] | ''>('');
  const [amountError, setAmountError] = useState<string | null>(null);
  const [asking, setAsking] = useState<number | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const intent = useIntentKey();
  const lost = useLostAnswer<number>();
  const write = useWrite();
  const most = waivable(statement);
  const doc = statement.invoice_no ?? B.noNumber;

  function submit(e: FormEvent) {
    e.preventDefault();
    let paise: number;
    try { paise = parseRupeesToPaise(amount.trim()); } catch { setAmountError(B.amountInvalid); return; }
    if (paise <= 0) { setAmountError(B.amountInvalid); return; }
    if (paise > most) { setAmountError(B.waiveOverCap(formatPaise(most))); return; }
    setAmountError(null);
    if (!reason) return;
    // A changed waiver after a lost answer is held once with a warning (API2-29).
    if (!lost.maySend({ amount_paise: paise, reason })) return;
    write.setError(null);
    // Read back the amount and the document before a numbered credit note is issued (UX-11).
    setAsking(paise);
  }

  function waive() {
    const paise = asking;
    if (paise === null || !reason) return;
    const body = { amount_paise: paise, reason };
    setDone(null);
    void write.run(async () => {
      let out: Op['CreditNoteOut'];
      try {
        out = await intent.run({ statement: statement.statement_id, ...body }, (idempotencyKey) =>
          api<Op['CreditNoteOut']>('POST', apiPath`/api/v1/admin/billing/statements/${statement.statement_id}/waive`,
            { body, idempotencyKey }));
      } catch (err) { lost.settle(body, paise, err); throw err; }
      lost.settle(body, paise);
      setAsking(null);
      setDone(B.waived(out.credit_note_no, formatPaise(out.total_paise), formatPaise(out.round_off_paise)));
      setAmount('');
      onDone();
    });
  }

  return (
    <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit} aria-labelledby="waive">
      <h3 id="waive">{B.waiveTitle}</h3>
      <p className="hint">{B.waiveGst}</p>
      <p className="hint" data-testid="waive-cap">{B.waiveCap(formatPaise(most))}</p>
      <Field label={B.waiveAmount} hint={B.waiveAmountHint} required error={amountError}>
        {(p) => <input {...p} value={amount} inputMode="decimal" onChange={(e) => setAmount(e.target.value)} />}
      </Field>
      <Field label={B.waiveReason} required>
        {(p) => <select {...p} value={reason} onChange={(e) => setReason(e.target.value as Op['WaiverReason'])}>
          <option value="">—</option>
          {WAIVER_REASONS.map((r) => <option key={r} value={r}>{B.waiveReasons[r]}</option>)}
        </select>}
      </Field>
      <button type="submit" disabled={write.busy || !amount.trim() || !reason}>{B.waive}</button>
      {lost.warning !== null ? <div role="alert" className="notice tone-warning"><Icon name="alert" />
        <p>{B.waiveLost(formatPaise(lost.warning))}</p></div> : null}
      {done ? <p role="status" className="notice tone-ok"><Icon name="check" /> {done}</p> : null}
      {asking === null ? <ErrorNotice error={write.error} /> : null}
      <ConfirmDialog open={asking !== null} busy={write.busy} danger title={B.waiveConfirmTitle} confirmLabel={B.waiveConfirm}
        onConfirm={waive} onCancel={() => setAsking(null)} error={write.error}>
        {asking !== null ? (
          <p><strong>{B.waiveConfirmBody(formatPaise(asking), paiseInWords(asking), doc,
            reason ? B.waiveReasons[reason] ?? reason : '')}</strong></p>
        ) : null}
      </ConfirmDialog>
    </form>
  );
}

function Party({ label, p }: { label: string; p: Op['PartyOut'] }) {
  return (
    <div className="party"><strong>{label}</strong>
      <p dir="auto">{p.name ?? ''}</p><p dir="auto">{p.address ?? ''}</p>
      {p.gstin ? <p className="mono">GSTIN {p.gstin}</p> : null}{p.state ? <p>{p.state}</p> : null}
    </div>
  );
}

export function StatementDetail({ id, onChanged }: { id: string; onChanged?(): void }) {
  const read = useApi<Op['StatementOut']>((signal) => api('GET', apiPath`/api/v1/admin/billing/statements/${id}`, { signal }),
    [id], { isEmpty: () => false });
  return (
    <StateView result={read}>
      {(s) => (
        <article aria-labelledby={`st-${s.statement_id}`} className="statement">
          <h3 id={`st-${s.statement_id}`}>{B.kinds[s.document_kind] ?? s.document_kind} {s.invoice_no ?? `(${B.noNumber})`} — {monthText(s.billing_month)}</h3>
          {s.trial ? <p className="notice tone-info">{B.trial}</p> : null}
          <div className="parties"><Party label={B.supplier} p={s.supplier} /><Party label={B.recipient} p={s.recipient} /></div>
          <dl className="facts">
            <dt>{B.plan}</dt><dd>{B.plans[s.billing_plan] ?? s.billing_plan} (v{s.price_list_version})</dd>
            <dt>{B.placeOfSupply}</dt><dd>{[s.place_of_supply_state, s.place_of_supply_code].filter(Boolean).join(' — ') || '—'}</dd>
            <dt>{B.reverseCharge}</dt><dd>{s.reverse_charge ? B.yes : B.no}</dd>
            <dt>SAC</dt><dd className="mono">{s.sac_code}</dd>
            <dt>{B.stCols.issued}</dt><dd>{formatDateOnly(s.issued_on)}</dd>
            <dt>{B.stCols.due}</dt><dd>{s.due_on ? formatDateOnly(s.due_on) : '—'}</dd>
          </dl>
          <div className="table-wrap"><table>
            <thead><tr><th scope="col">{B.dCols.item}</th><th scope="col">{B.dCols.description}</th><th scope="col">{B.dCols.qty}</th>
              <th scope="col">{B.dCols.unit}</th><th scope="col">{B.dCols.amount}</th></tr></thead>
            <tbody>{s.lines.map((l, i) => (
              <tr key={i}><td>{B.lines[l.item] ?? l.item}</td><td dir="auto">{l.description}</td><td>{l.quantity}</td>
                <td>{formatPaise(l.unit_paise)}</td><td>{formatPaise(l.amount_paise)}</td></tr>
            ))}</tbody>
          </table></div>
          <dl className="facts totals" data-testid="tax-heads">
            <dt>{B.taxable}</dt><dd>{formatPaise(s.taxable_paise)}</dd>
            {s.cgst_paise || s.sgst_paise ? <><dt>{B.cgst} {B.gst(s.cgst_rate_bp)}</dt><dd>{formatPaise(s.cgst_paise)}</dd>
              <dt>{B.sgst} {B.gst(s.sgst_rate_bp)}</dt><dd>{formatPaise(s.sgst_paise)}</dd></> : null}
            {s.igst_paise ? <><dt>{B.igst} {B.gst(s.igst_rate_bp)}</dt><dd>{formatPaise(s.igst_paise)}</dd></> : null}
            <dt>{B.total}</dt><dd><strong>{formatPaise(s.total_paise)}</strong></dd>
          </dl>
          {s.credit_notes.length > 0 ? (
            <>
              <h4>{B.creditNotes}</h4>
              <ul data-testid="credit-notes">{s.credit_notes.map((c) => (
                <li key={c.credit_note_no}>{B.cnKinds[c.credit_note_kind] ?? c.credit_note_kind} {c.credit_note_no} — {formatDateOnly(c.issued_on)}:
                  {' '}{formatPaise(c.total_paise)} ({B.taxable} {formatPaise(c.taxable_paise)}, {B.roundOff} {formatPaise(c.round_off_paise)})</li>
              ))}</ul>
            </>
          ) : null}
          {/* A statement without tax (₹0) has nothing to waive (billing/statements.py: NOTHING_TO_WAIVE — API-24). */}
          {s.document_kind === 'STATEMENT' ? null
            : <Waive statement={s} onDone={() => { read.reload(); onChanged?.(); }} />}
        </article>
      )}
    </StateView>
  );
}

export function StatementsList({ labId, version = 0, onChanged }: { labId?: string; version?: number; onChanged?(): void }) {
  const [month, setMonth] = useState('');
  const [query, setQuery] = useState('');
  const [openId, setOpenId] = useState<string | null>(null);
  const read = useApi<Op['StatementsOut']>((signal) => api('GET', withQuery('/api/v1/admin/billing/statements',
    { month: query || undefined, lab_id: labId }), { signal }), [query, labId, version]);
  return (
    <section aria-labelledby="statements">
      <h2 id="statements">{B.statements}</h2>
      {/* implicit-submit: allowed — one month field that only filters the list (nothing is written) */}
      <form onSubmit={(e) => { e.preventDefault(); setQuery(MONTH.test(month) ? month : ''); }}>
        <Field label={B.month}>{(p) => <input {...p} type="month" value={month} onChange={(e) => setMonth(e.target.value)} />}</Field>
        <button type="submit">{B.show}</button>
      </form>
      <StateView result={read} empty={<p>{B.none}</p>}>
        {(data) => (
          <div className="table-wrap"><table>
            <thead><tr>{[B.stCols.kind, B.stCols.no, B.stCols.lab, B.stCols.month, B.stCols.issued, B.stCols.due, B.stCols.total]
              .map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
            <tbody>{data.items.map((s) => (
              <tr key={s.statement_id}>
                <td>{B.kinds[s.document_kind] ?? s.document_kind}</td>
                <td><button type="button" className="link" onClick={() => setOpenId(openId === s.statement_id ? null : s.statement_id)}>
                  {B.open(s.invoice_no ?? B.noNumber)}</button></td>
                <td><Link className="mono" to={`/operator/billing/labs/${s.lab_id}`}>{s.lab_id}</Link></td>
                <td>{monthText(s.billing_month)}</td><td>{formatDateOnly(s.issued_on)}</td>
                <td>{s.due_on ? formatDateOnly(s.due_on) : '—'}</td><td>{formatPaise(s.total_paise)}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </StateView>
      {openId ? <StatementDetail id={openId} onChanged={onChanged} /> : null}
    </section>
  );
}

export function PlanAssignForm({ labId, onDone }: { labId: string; onDone?(): void }) {
  const [plan, setPlan] = useState<Op['LabPlan'] | ''>('');
  const [from, setFrom] = useState('');
  const [trial, setTrial] = useState('');
  const [reason, setReason] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const intent = useIntentKey();
  const lost = useLostAnswer<{ plan: string; from: string }>();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!plan || !MONTH.test(from) || !reason.trim() || (trial && !MONTH.test(trial))) return;
    const body = { plan, effective_from: from, reason: reason.trim(), ...(trial ? { trial_until: trial } : {}) };
    // A changed assignment after a lost answer is held once with a warning (API2-29).
    if (!lost.maySend(body)) return;
    const what = { plan: B.plans[plan] ?? plan, from: monthText(from) };
    setDone(null);
    void write.run(async () => {
      let out: Op['PlanAssignmentOut'];
      try {
        out = await intent.run({ labId, ...body }, (idempotencyKey) => api<Op['PlanAssignmentOut']>('POST',
          apiPath`/api/v1/admin/billing/labs/${labId}/plan`, { body, idempotencyKey }));
      } catch (err) { lost.settle(body, what, err); throw err; }
      lost.settle(body, what);
      setDone(B.assigned(B.plans[out.billing_plan] ?? out.billing_plan, monthText(out.effective_from)));
      // The lab's summary shows the next plan: read it again (API-17).
      onDone?.();
    });
  }

  return (
    <section aria-labelledby="plan">
      <h2 id="plan">{B.planTitle}</h2>
      <p className="hint">{B.planHint}</p>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={B.plan_} required>
          {(p) => <select {...p} value={plan} onChange={(e) => setPlan(e.target.value as Op['LabPlan'])}>
            <option value="">—</option>{PLANS.map((x) => <option key={x} value={x}>{B.plans[x]}</option>)}
          </select>}
        </Field>
        <Field label={B.from} required>{(p) => <input {...p} type="month" value={from} onChange={(e) => setFrom(e.target.value)} />}</Field>
        <Field label={B.trialUntil}>{(p) => <input {...p} type="month" value={trial} onChange={(e) => setTrial(e.target.value)} />}</Field>
        <Field label={B.planReason} required>{(p) => <input {...p} value={reason} maxLength={200} onChange={(e) => setReason(e.target.value)} />}</Field>
        <button type="submit" disabled={write.busy || !plan || !MONTH.test(from) || !reason.trim()}>{B.assign}</button>
      </form>
      {lost.warning !== null ? <div role="alert" className="notice tone-warning"><Icon name="alert" />
        <p>{B.planLost(lost.warning.plan, lost.warning.from)}</p></div> : null}
      {done ? <p role="status" className="notice tone-ok"><Icon name="check" /> {done}</p> : null}
      <ErrorNotice error={write.error} />
    </section>
  );
}

export default function BillingDocuments({ title }: { title: string }) {
  const [version, setVersion] = useState(0);
  return (
    <PageFrame title={title}>
      <PriceLists />
      <IssueRun onIssued={() => setVersion((v) => v + 1)} />
      <StatementsList version={version} />
      <Dues />
    </PageFrame>
  );
}

