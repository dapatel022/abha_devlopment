/**
 * Money in (plan WEB A25b; backend/app/billing/router_admin.py): the dues list by stage (with the API's
 * `billing_stage_note` as sent), and for one lab — recording a payment (the same payment again answers 200 "already
 * recorded as"; an ABHA-shaped reference is refused), reversing one (reason + Idempotency-Key), and TDS awaited holds
 * (create with a year and quarter, list, cancel — each with an Idempotency-Key). Amounts are typed in rupees and sent
 * as integer paise (string arithmetic, format/money.ts).
 */
import { useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { api } from '../../api/client';
import { formatPaise, parseRupeesToPaise } from '../../format/money';
import { formatDateOnly } from '../../format/time';
import { OT, type Op } from '../../text/operator';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { useIntentKey } from './BillingDocuments';

const M = OT.money;
type Method = Exclude<Op['PaymentMethod'], 'PROVIDER'>;
const METHODS: Method[] = ['BANK_TRANSFER', 'UPI', 'CHEQUE', 'TDS_DEDUCTED'];
const REVERSE_REASONS = Object.keys(M.reasons) as Op['PaymentReversalReason'][];
const STAGES = Object.keys(M.stages) as Op['DuesStage'][];
const FY = /^\d{4}-\d{2}$/;

function rupees(text: string): number | null {
  try {
    const p = parseRupeesToPaise(text.trim());
    return p > 0 ? p : null;
  } catch {
    return null;
  }
}

export function Dues() {
  const [stage, setStage] = useState<Op['DuesStage'] | ''>('');
  const read = useApi<Op['DuesOut']>((signal) => api('GET', `/api/v1/admin/billing/dues${stage ? `?stage=${stage}` : ''}`,
    { signal }), [stage]);
  return (
    <section aria-labelledby="dues">
      <h2 id="dues">{M.duesTitle}</h2>
      <p className="hint">{M.nothingOnline}</p>
      <Field label={M.stage}>
        {(p) => <select {...p} value={stage} onChange={(e) => setStage(e.target.value as Op['DuesStage'])}>
          <option value="">{M.any}</option>{STAGES.map((s) => <option key={s} value={s}>{M.stages[s]}</option>)}
        </select>}
      </Field>
      <StateView result={read} empty={<p>{M.noDues}</p>}>
        {(data) => (
          <table>
            <thead><tr>{[M.dCols.lab, M.dCols.stage, M.dCols.balance, M.dCols.oldest, M.dCols.tds].map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
            <tbody>{data.items.map((d) => (
              <tr key={d.lab_id}>
                <td><Link className="mono" to={`/operator/billing/labs/${d.lab_id}`}>{d.lab_id}</Link></td>
                <td>{M.stages[d.billing_stage] ?? d.billing_stage}{d.billing_stage_note ? <p className="hint">{d.billing_stage_note}</p> : null}</td>
                <td>{formatPaise(d.balance_paise)}</td>
                <td>{d.oldest_unpaid_due_on ? formatDateOnly(d.oldest_unpaid_due_on) : '—'}</td>
                <td>{d.tds_held_paise ? M.tdsHeld(formatPaise(d.tds_held_paise), d.tds_held_until ? formatDateOnly(d.tds_held_until) : null) : '—'}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </StateView>
    </section>
  );
}

export function LabSummary({ labId, version }: { labId: string; version: number }) {
  const read = useApi<Op['BillingSummaryOut']>((signal) => api('GET', `/api/v1/admin/billing/labs/${labId}/summary`, { signal }),
    [labId, version], { isEmpty: () => false });
  const c = M.sCols;
  const plans = OT.billing.plans;
  return (
    <section aria-labelledby="summary">
      <h2 id="summary">{M.summaryTitle}</h2>
      <StateView result={read}>
        {(s) => (
          <>
            <dl className="facts" data-testid="lab-summary">
              <dt>{c.plan}</dt><dd>{plans[s.billing_plan] ?? s.billing_plan}</dd>
              <dt>{c.monthly}</dt><dd>{s.plan_monthly_paise === null ? '—' : formatPaise(s.plan_monthly_paise)}{s.prices_before_gst ? ` (${M.beforeGst})` : ''}</dd>
              <dt>{c.fee}</dt><dd>{s.order_fee_paise === null ? '—' : formatPaise(s.order_fee_paise)}</dd>
              <dt>{c.gst}</dt><dd>{s.gst_rate_bp === null ? '—' : OT.billing.gst(s.gst_rate_bp)}</dd>
              <dt>{c.balance}</dt><dd><strong>{formatPaise(s.balance_paise)}</strong></dd>
              <dt>{c.stage}</dt><dd>{M.stages[s.billing_stage] ?? s.billing_stage}</dd>
              <dt>{c.oldest}</dt><dd>{s.oldest_unpaid_due_on ? formatDateOnly(s.oldest_unpaid_due_on) : '—'}</dd>
              <dt>{c.tds}</dt><dd data-testid="tds-held">{s.tds_held_paise ? M.tdsHeld(formatPaise(s.tds_held_paise),
                s.tds_held_until ? formatDateOnly(s.tds_held_until) : null) : M.none}</dd>
              <dt>{c.next}</dt><dd>{s.next_billing_plan && s.next_billing_plan_from
                ? M.nextPlan(plans[s.next_billing_plan] ?? s.next_billing_plan, s.next_billing_plan_from) : M.none}</dd>
              <dt>{c.nextPrices}</dt><dd>{s.next_price_list_version !== null && s.next_price_list_from
                ? M.nextPrices(s.next_price_list_version, formatDateOnly(s.next_price_list_from)) : M.none}</dd>
              <dt>{c.trial}</dt><dd>{s.trial_until ?? '—'}</dd>
              <dt>{c.gstin}</dt><dd className="mono">{s.gstin ?? '—'}</dd>
              <dt>{c.pos}</dt><dd>{s.place_of_supply_state ?? '—'}</dd>
            </dl>
            {s.credit_explanation ? <p className="notice tone-info">{s.credit_explanation}</p> : null}
          </>
        )}
      </StateView>
    </section>
  );
}

function ReverseForm({ initialId, onDone }: { initialId?: string; onDone(): void }) {
  const [id, setId] = useState(initialId ?? '');
  const [reason, setReason] = useState<Op['PaymentReversalReason'] | ''>('');
  const [asking, setAsking] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const keyFor = useIntentKey();
  const write = useWrite();

  function go() {
    const body = { reason };
    const idempotencyKey = keyFor({ id: id.trim(), ...body });
    void write.run(async () => {
      try {
        const out = await api<Op['PaymentOut']>('POST', `/api/v1/admin/billing/payments/${id.trim()}/reverse`, { body, idempotencyKey });
        setDone(M.reversed(formatPaise(Math.abs(out.amount_paise))));
        onDone();
      } finally {
        setAsking(false);
      }
    });
  }

  return (
    <form onSubmit={(e) => { e.preventDefault(); if (id.trim() && reason) setAsking(true); }} noValidate aria-labelledby="reverse">
      <h3 id="reverse">{M.reverseTitle}</h3>
      <Field label={M.paymentId} required>{(p) => <input {...p} value={id} className="mono" onChange={(e) => setId(e.target.value)} />}</Field>
      <Field label={M.reverseReason} required>
        {(p) => <select {...p} value={reason} onChange={(e) => setReason(e.target.value as Op['PaymentReversalReason'])}>
          <option value="">—</option>{REVERSE_REASONS.map((r) => <option key={r} value={r}>{M.reasons[r]}</option>)}
        </select>}
      </Field>
      <button type="submit" disabled={write.busy || !id.trim() || !reason}>{M.reverse}</button>
      {done ? <p role="status" className="notice tone-ok"><Icon name="check" /> {done}</p> : null}
      <ErrorNotice error={write.error} />
      <ConfirmDialog open={asking} title={M.reverseConfirm} confirmLabel={M.reverse} danger busy={write.busy}
        onConfirm={go} onCancel={() => setAsking(false)}><p>{M.reverseBody}</p></ConfirmDialog>
    </form>
  );
}

export function PaymentForm({ labId, onDone }: { labId: string; onDone(): void }) {
  const [amount, setAmount] = useState('');
  const [method, setMethod] = useState<Method>('BANK_TRANSFER');
  const [reference, setReference] = useState('');
  const [on, setOn] = useState('');
  const [fy, setFy] = useState('');
  const [quarter, setQuarter] = useState('');
  const [errors, setErrors] = useState<{ amount?: string; tds?: string }>({});
  const [said, setSaid] = useState<string | null>(null);
  const [last, setLast] = useState<string | null>(null);
  const write = useWrite();
  const tds = method === 'TDS_DEDUCTED';

  function submit(e: FormEvent) {
    e.preventDefault();
    const paise = rupees(amount);
    const next: { amount?: string; tds?: string } = {};
    if (paise === null) next.amount = M.amountInvalid;
    if (tds && (!fy || !quarter)) next.tds = M.tdsNeeds;
    else if (tds && !FY.test(fy)) next.tds = M.fyInvalid;
    setErrors(next);
    if (next.amount || next.tds || !reference.trim() || !on || paise === null) return;
    const body = { amount_paise: paise, method, reference: reference.trim(), received_on: on,
      ...(tds ? { tds_financial_year: fy, tds_quarter: Number(quarter) } : {}) };
    setSaid(null);
    void write.run(async () => {
      const res = await fetchPayment(labId, body);
      const out = res.body;
      setLast(out.payment_id);
      setSaid(res.status === 200
        ? M.already(out.payment_id, formatPaise(out.amount_paise), formatDateOnly(out.received_on), out.reference)
        : M.recorded(formatPaise(out.amount_paise), out.reference));
      onDone();
    });
  }

  const abhaShaped = write.error?.code === 'IDENTIFIER_IN_TEXT';
  return (
    <section aria-labelledby="payment">
      <h2 id="payment">{M.paymentTitle}</h2>
      <form onSubmit={submit} noValidate>
        <Field label={M.amount} hint={M.amountHint} required error={errors.amount}>
          {(p) => <input {...p} value={amount} inputMode="decimal" onChange={(e) => setAmount(e.target.value)} />}
        </Field>
        <Field label={M.method}>
          {(p) => <select {...p} value={method} onChange={(e) => setMethod(e.target.value as Method)}>
            {METHODS.map((m) => <option key={m} value={m}>{M.methods[m]}</option>)}
          </select>}
        </Field>
        <Field label={M.reference} hint={M.referenceHint} required>
          {(p) => <input {...p} value={reference} className="mono" maxLength={64} autoComplete="off" onChange={(e) => setReference(e.target.value)} />}
        </Field>
        <Field label={M.receivedOn} required>{(p) => <input {...p} type="date" value={on} onChange={(e) => setOn(e.target.value)} />}</Field>
        {tds ? (
          <>
            <Field label={M.fy} required error={errors.tds}>{(p) => <input {...p} value={fy} maxLength={7} onChange={(e) => setFy(e.target.value)} />}</Field>
            <Field label={M.quarter} required>
              {(p) => <select {...p} value={quarter} onChange={(e) => setQuarter(e.target.value)}>
                <option value="">—</option>{[1, 2, 3, 4].map((q) => <option key={q} value={q}>{M.quarters[q]}</option>)}
              </select>}
            </Field>
          </>
        ) : null}
        <button type="submit" className="primary" disabled={write.busy}>{M.record}</button>
      </form>
      {said ? <p role="status" className="notice tone-ok" data-testid="payment-said"><Icon name="check" /> {said}</p> : null}
      {abhaShaped ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{M.abhaShaped}</p></div>
        : <ErrorNotice error={write.error} />}
      {last ? <ReverseForm key={last} initialId={last} onDone={onDone} /> : <ReverseForm onDone={onDone} />}
    </section>
  );
}

/**
 * The payments route answers 201 for a new payment and 200 for the same payment already recorded — the page must tell
 * them apart, so this one call reads the status (the shared client returns only the body).
 */
async function fetchPayment(labId: string, body: unknown): Promise<{ status: number; body: Op['PaymentOut'] }> {
  let status = 201;
  const out = await api<Op['PaymentOut']>('POST', `/api/v1/admin/billing/labs/${labId}/payments`,
    { body, onStatus: (s: number) => { status = s; } });
  return { status, body: out };
}

export function TdsHolds({ labId, onChanged }: { labId: string; onChanged(): void }) {
  const list = useApi<Op['TdsAwaitedListOut']>((signal) => api('GET', `/api/v1/admin/billing/labs/${labId}/tds-awaited`, { signal }), [labId]);
  const [amount, setAmount] = useState('');
  const [fy, setFy] = useState('');
  const [quarter, setQuarter] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState<Op['TdsAwaitedOut'] | null>(null);
  const keyFor = useIntentKey();
  const cancelKeyFor = useIntentKey();
  const write = useWrite();

  function create(e: FormEvent) {
    e.preventDefault();
    const paise = rupees(amount);
    if (paise === null) { setError(M.amountInvalid); return; }
    if (!FY.test(fy) || !quarter) { setError(!FY.test(fy) ? M.fyInvalid : M.tdsNeeds); return; }
    setError(null);
    const body = { amount_paise: paise, financial_year: fy, quarter: Number(quarter) };
    const idempotencyKey = keyFor({ labId, ...body });
    void write.run(async () => {
      await api('POST', `/api/v1/admin/billing/labs/${labId}/tds-awaited`, { body, idempotencyKey });
      setAmount('');
      list.reload();
      onChanged();
    });
  }

  function cancel() {
    const hold = cancelling;
    if (!hold) return;
    const idempotencyKey = cancelKeyFor({ cancel: hold.tds_awaited_id });
    void write.run(async () => {
      try {
        await api('POST', `/api/v1/admin/billing/tds-awaited/${hold.tds_awaited_id}/cancel`, { idempotencyKey });
        list.reload();
        onChanged();
      } finally {
        setCancelling(null);
      }
    });
  }

  return (
    <section aria-labelledby="tds">
      <h2 id="tds">{M.tdsTitle}</h2>
      <p className="hint">{M.tdsHint}</p>
      <form onSubmit={create} noValidate>
        <Field label={M.amount} required error={error}>{(p) => <input {...p} value={amount} inputMode="decimal" onChange={(e) => setAmount(e.target.value)} />}</Field>
        <Field label={M.fy} required>{(p) => <input {...p} value={fy} maxLength={7} onChange={(e) => setFy(e.target.value)} />}</Field>
        <Field label={M.quarter} required>
          {(p) => <select {...p} value={quarter} onChange={(e) => setQuarter(e.target.value)}>
            <option value="">—</option>{[1, 2, 3, 4].map((q) => <option key={q} value={q}>{M.quarters[q]}</option>)}
          </select>}
        </Field>
        <button type="submit" disabled={write.busy}>{M.tdsCreate}</button>
      </form>
      <ErrorNotice error={write.error} />
      <h3>{M.tdsList}</h3>
      <StateView result={list} empty={<p>{M.tdsNone}</p>}>
        {(data) => (
          <table>
            <thead><tr>{[M.tCols.fy, M.tCols.q, M.tCols.amount, M.tCols.held, M.tCols.until, M.tCols.state].map((h) => <th key={h} scope="col">{h}</th>)}
              <th scope="col"><span className="sr-only">{M.tdsCancelConfirm}</span></th></tr></thead>
            <tbody>{data.items.map((h) => (
              <tr key={h.tds_awaited_id}>
                <td>{h.financial_year}</td><td>Q{h.quarter}</td><td>{formatPaise(h.amount_paise)}</td>
                <td>{formatPaise(h.tds_held_paise ?? 0)}</td><td>{formatDateOnly(h.held_until)}</td>
                <td>{h.cancelled ? M.tdsCancelled : M.tdsLive}</td>
                <td>{h.cancelled ? null : <button type="button" disabled={write.busy} onClick={() => setCancelling(h)}>{M.tdsCancel(h.financial_year, h.quarter)}</button>}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </StateView>
      <ConfirmDialog open={cancelling !== null} title={M.tdsCancelConfirm} confirmLabel={OT.actions.confirm} danger busy={write.busy}
        onConfirm={cancel} onCancel={() => setCancelling(null)}><p>{M.tdsCancelBody}</p></ConfirmDialog>
    </section>
  );
}
