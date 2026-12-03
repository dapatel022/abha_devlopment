/**
 * The operator's billing documents (plan WEB A25a; backend/app/billing/router_admin.py): price lists (read-only),
 * issue runs (each lab-month's result; BILLING_STARTS_LATER said as skipped; PER_ORDER_FEE_NOT_ALLOWED offers the
 * re-issue with the order fee at ₹0), statements and their detail (tax heads, place of supply, reverse charge, credit
 * notes with round-off), waivers, and a lab's plan by whole months. Money arrives in integer paise; typed rupees are
 * parsed to paise by string arithmetic (format/money.ts). Money writes carry one Idempotency-Key per intent.
 */
import { useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { api, newIdempotencyKey } from '../../api/client';
import { formatPaise, parseRupeesToPaise } from '../../format/money';
import { formatDateOnly } from '../../format/time';
import { OT, type Op } from '../../text/operator';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { Dues } from './BillingMoney';

const B = OT.billing;
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;
const WAIVER_REASONS = Object.keys(B.waiveReasons) as Op['WaiverReason'][];
const PLANS = Object.keys(B.plans) as Op['LabPlan'][];

/** One Idempotency-Key per intent: the same body again (a retry) reuses it; a different body is a new intent. */
export function useIntentKey() {
  const ref = useRef<{ body: string; key: string } | null>(null);
  return (body: unknown) => {
    const text = JSON.stringify(body);
    if (!ref.current || ref.current.body !== text) ref.current = { body: text, key: newIdempotencyKey() };
    return ref.current.key;
  };
}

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
          <table>
            <thead><tr>{[c.version, c.from, c.standard, c.api, c.order, c.apiOrder, c.abha, c.gst, c.sac, c.fee]
              .map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
            <tbody>{data.items.map((p) => (
              <tr key={p.price_list_version}>
                <td>v{p.price_list_version}</td><td>{formatDateOnly(p.effective_from)}</td>
                <td>{formatPaise(p.standard_monthly_paise)}</td><td>{formatPaise(p.api_monthly_paise)}</td>
                <td>{formatPaise(p.order_completed_paise)}</td><td>{formatPaise(p.api_order_paise)}</td>
                <td>{formatPaise(p.abha_report_paise)}</td><td>{B.gst(p.gst_rate_bp)}</td><td className="mono">{p.sac_code}</td>
                <td>{p.per_order_fee_enabled ? B.feeOn : B.feeOff}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </StateView>
    </section>
  );
}

function IssueRun({ onIssued }: { onIssued(): void }) {
  const [through, setThrough] = useState('');
  const [labId, setLabId] = useState('');
  const [open, setOpen] = useState(false);
  const [results, setResults] = useState<Op['IssueResultOut'][] | null>(null);
  const write = useWrite();

  function issue(body: Partial<Op['IssueIn']> & { through: string }) {
    void write.run(async () => {
      const out = await api<Op['IssueResultsOut']>('POST', '/api/v1/admin/billing/statements/issue', { body });
      setResults(out.results);
      onIssued();
    });
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!MONTH.test(through)) return;
    issue({ through, ...(labId.trim() ? { lab_id: labId.trim() } : {}), ...(open ? { allow_open_month: true } : {}) });
  }

  return (
    <section aria-labelledby="issue">
      <h2 id="issue">{B.issueTitle}</h2>
      <p className="hint">{B.issueHint}</p>
      <form onSubmit={submit} noValidate>
        <Field label={B.through} required>
          {(p) => <input {...p} type="month" value={through} onChange={(e) => setThrough(e.target.value)} />}
        </Field>
        <Field label={B.labId}>
          {(p) => <input {...p} value={labId} className="mono" onChange={(e) => setLabId(e.target.value)} />}
        </Field>
        <label><input type="checkbox" checked={open} onChange={(e) => setOpen(e.target.checked)} /> {B.openMonth}</label>
        <button type="submit" className="primary" disabled={write.busy || !MONTH.test(through)}>{B.issue}</button>
      </form>
      <ErrorNotice error={write.error} />
      {results ? (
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
                    onClick={() => issue({ through: r.billing_month, lab_id: r.lab_id, order_fee_zero: true })}>{B.reissueZero}</button></>
                ) : null}
              </td>
            </tr>
          ))}</tbody>
        </table>
      ) : null}
    </section>
  );
}

function Waive({ statement, onDone }: { statement: Op['StatementOut']; onDone(): void }) {
  const [amount, setAmount] = useState('');
  const [reason, setReason] = useState<Op['WaiverReason'] | ''>('');
  const [amountError, setAmountError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const keyFor = useIntentKey();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    let paise: number;
    try { paise = parseRupeesToPaise(amount.trim()); } catch { setAmountError(B.amountInvalid); return; }
    if (paise <= 0) { setAmountError(B.amountInvalid); return; }
    setAmountError(null);
    if (!reason) return;
    const body = { amount_paise: paise, reason };
    const idempotencyKey = keyFor({ statement: statement.statement_id, ...body });
    setDone(null);
    void write.run(async () => {
      const out = await api<Op['CreditNoteOut']>('POST', `/api/v1/admin/billing/statements/${statement.statement_id}/waive`,
        { body, idempotencyKey });
      setDone(B.waived(out.credit_note_no, formatPaise(out.total_paise), formatPaise(out.round_off_paise)));
      setAmount('');
      onDone();
    });
  }

  return (
    <form onSubmit={submit} noValidate aria-labelledby="waive">
      <h3 id="waive">{B.waiveTitle}</h3>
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
      {done ? <p role="status" className="notice tone-ok"><Icon name="check" /> {done}</p> : null}
      <ErrorNotice error={write.error} />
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

export function StatementDetail({ id }: { id: string }) {
  const read = useApi<Op['StatementOut']>((signal) => api('GET', `/api/v1/admin/billing/statements/${id}`, { signal }), [id],
    { isEmpty: () => false });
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
          <table>
            <thead><tr><th scope="col">{B.dCols.item}</th><th scope="col">{B.dCols.description}</th><th scope="col">{B.dCols.qty}</th>
              <th scope="col">{B.dCols.unit}</th><th scope="col">{B.dCols.amount}</th></tr></thead>
            <tbody>{s.lines.map((l, i) => (
              <tr key={i}><td>{B.lines[l.item] ?? l.item}</td><td dir="auto">{l.description}</td><td>{l.quantity}</td>
                <td>{formatPaise(l.unit_paise)}</td><td>{formatPaise(l.amount_paise)}</td></tr>
            ))}</tbody>
          </table>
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
          <Waive statement={s} onDone={read.reload} />
        </article>
      )}
    </StateView>
  );
}

export function StatementsList({ labId, version = 0 }: { labId?: string; version?: number }) {
  const [month, setMonth] = useState('');
  const [query, setQuery] = useState('');
  const [openId, setOpenId] = useState<string | null>(null);
  const read = useApi<Op['StatementsOut']>((signal) => {
    const p = new URLSearchParams(query);
    if (labId) p.set('lab_id', labId);
    return api('GET', `/api/v1/admin/billing/statements?${p.toString()}`, { signal });
  }, [query, labId, version]);
  return (
    <section aria-labelledby="statements">
      <h2 id="statements">{B.statements}</h2>
      <form onSubmit={(e) => { e.preventDefault(); setQuery(MONTH.test(month) ? `month=${month}` : ''); }}>
        <Field label={B.month}>{(p) => <input {...p} type="month" value={month} onChange={(e) => setMonth(e.target.value)} />}</Field>
        <button type="submit">{B.show}</button>
      </form>
      <StateView result={read} empty={<p>{B.none}</p>}>
        {(data) => (
          <table>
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
          </table>
        )}
      </StateView>
      {openId ? <StatementDetail id={openId} /> : null}
    </section>
  );
}

export function PlanAssignForm({ labId }: { labId: string }) {
  const [plan, setPlan] = useState<Op['LabPlan'] | ''>('');
  const [from, setFrom] = useState('');
  const [trial, setTrial] = useState('');
  const [reason, setReason] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const keyFor = useIntentKey();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!plan || !MONTH.test(from) || !reason.trim() || (trial && !MONTH.test(trial))) return;
    const body = { plan, effective_from: from, reason: reason.trim(), ...(trial ? { trial_until: trial } : {}) };
    const idempotencyKey = keyFor({ labId, ...body });
    setDone(null);
    void write.run(async () => {
      const out = await api<Op['PlanAssignmentOut']>('POST', `/api/v1/admin/billing/labs/${labId}/plan`, { body, idempotencyKey });
      setDone(B.assigned(B.plans[out.billing_plan] ?? out.billing_plan, monthText(out.effective_from)));
    });
  }

  return (
    <section aria-labelledby="plan">
      <h2 id="plan">{B.planTitle}</h2>
      <p className="hint">{B.planHint}</p>
      <form onSubmit={submit} noValidate>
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

