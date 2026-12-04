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
import { apiPath, isUuid, withQuery } from '../../api/path';
import { formatPaise, parseRupeesToPaise } from '../../format/money';
import { formatDateOnly } from '../../format/time';
import { paiseInWords } from '../../format/words';
import { OT, type Op } from '../../text/operator';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useIntentKey } from '../../ui/intent';
import { useWrite } from '../../ui/useWrite';
import { monthText } from './BillingDocuments';
import { useLostAnswer } from '../../ui/lostAnswer';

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
  const read = useApi<Op['DuesOut']>((signal) => api('GET', withQuery('/api/v1/admin/billing/dues',
    { stage: stage || undefined }), { signal }), [stage]);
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
          <div className="table-wrap"><table>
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
          </table></div>
        )}
      </StateView>
    </section>
  );
}

export function LabSummary({ labId, version }: { labId: string; version: number }) {
  const read = useApi<Op['BillingSummaryOut']>((signal) => api('GET', apiPath`/api/v1/admin/billing/labs/${labId}/summary`,
    { signal }), [labId, version], { isEmpty: () => false });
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
                ? M.nextPlan(plans[s.next_billing_plan] ?? s.next_billing_plan, monthText(s.next_billing_plan_from)) : M.none}</dd>
              <dt>{c.nextPrices}</dt><dd>{s.next_price_list_version !== null && s.next_price_list_from
                ? M.nextPrices(s.next_price_list_version, monthText(s.next_price_list_from)) : M.none}</dd>
              <dt>{c.trial}</dt><dd>{s.trial_until ? monthText(s.trial_until) : '—'}</dd>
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

/** The payment just recorded on this page (its amount is known); a typed id's amount is not (no route reads one). */
interface KnownPayment { id: string; amount_paise: number }

function ReverseForm({ known, onDone }: { known?: KnownPayment; onDone(): void }) {
  const [id, setId] = useState(known?.id ?? '');
  const [idError, setIdError] = useState<string | null>(null);
  const [reason, setReason] = useState<Op['PaymentReversalReason'] | ''>('');
  const [asking, setAsking] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();
  const typed = id.trim();
  const amount = known && known.id === typed ? formatPaise(known.amount_paise) : null;

  function ask(e: FormEvent) {
    e.preventDefault();
    if (!typed || !reason) return;
    // A pasted "../../members/<id>/unsuspend#" is never sent anywhere (web review r1, Y-13 / SEC-1).
    if (!isUuid(typed)) { setIdError(M.paymentIdInvalid); return; }
    setIdError(null);
    write.setError(null);
    setAsking(true);
  }

  function go() {
    const body = { reason };
    void write.run(async () => {
      const out = await intent.run({ id: typed, ...body }, (idempotencyKey) => api<Op['PaymentOut']>('POST',
        apiPath`/api/v1/admin/billing/payments/${typed}/reverse`, { body, idempotencyKey }));
      setAsking(false);
      setDone(M.reversed(formatPaise(Math.abs(out.amount_paise ?? 0))));
      onDone();
    });
  }

  return (
    <form onSubmit={ask} noValidate onKeyDown={noImplicitSubmit} aria-labelledby="reverse">
      <h3 id="reverse">{M.reverseTitle}</h3>
      <Field label={M.paymentId} required error={idError}>
        {(p) => <input {...p} value={id} className="mono" autoComplete="off" onChange={(e) => setId(e.target.value)} />}
      </Field>
      <Field label={M.reverseReason} required>
        {(p) => <select {...p} value={reason} onChange={(e) => setReason(e.target.value as Op['PaymentReversalReason'])}>
          <option value="">—</option>{REVERSE_REASONS.map((r) => <option key={r} value={r}>{M.reasons[r]}</option>)}
        </select>}
      </Field>
      <button type="submit" disabled={write.busy || !typed || !reason}>{M.reverse}</button>
      {done ? <p role="status" className="notice tone-ok"><Icon name="check" /> {done}</p> : null}
      {asking ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking} title={M.reverseConfirm} confirmLabel={M.reverse} danger busy={write.busy}
        onConfirm={go} onCancel={() => setAsking(false)} error={write.error}>
        {/* Names the payment, its amount when known, and the reason (UX-12). */}
        <p className="mono"><strong>{M.reverseConfirmPayment(typed)}</strong></p>
        <p>{amount ? M.reverseConfirmAmount(amount) : M.reverseConfirmUnknown}</p>
        <p>{M.reverseConfirmReason(reason ? M.reasons[reason] ?? reason : '')}</p>
        <p>{M.reverseBody}</p>
      </ConfirmDialog>
    </form>
  );
}

type PaymentBody = { amount_paise: number; method: Method; reference: string; received_on: string; tds_financial_year?: string;
  tds_quarter?: number };
type PaymentErrors = { amount?: string; reference?: string; on?: string; fy?: string; quarter?: string };

export function PaymentForm({ labId, onDone }: { labId: string; onDone(): void }) {
  const [amount, setAmount] = useState('');
  const [method, setMethod] = useState<Method>('BANK_TRANSFER');
  const [reference, setReference] = useState('');
  const [on, setOn] = useState('');
  const [fy, setFy] = useState('');
  const [quarter, setQuarter] = useState('');
  const [errors, setErrors] = useState<PaymentErrors>({});
  const [asking, setAsking] = useState<PaymentBody | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const [last, setLast] = useState<KnownPayment | null>(null);
  const write = useWrite();
  const tds = method === 'TDS_DEDUCTED';

  /** Every field is checked with a message (UX-13), then the amount is read back in words and figures (Y-7). */
  function submit(e: FormEvent) {
    e.preventDefault();
    const paise = rupees(amount);
    const next: PaymentErrors = {};
    if (paise === null) next.amount = M.amountInvalid;
    if (!reference.trim()) next.reference = M.referenceNeeded;
    if (!on) next.on = M.dateNeeded;
    if (tds && !fy && !quarter) next.fy = M.tdsNeeds;
    else if (tds && !FY.test(fy)) next.fy = fy ? M.fyInvalid : M.tdsNeeds;
    if (tds && !quarter && !next.fy) next.quarter = M.quarterNeeded;
    setErrors(next);
    if (Object.keys(next).length > 0 || paise === null) return;
    write.setError(null);
    setAsking({ amount_paise: paise, method, reference: reference.trim(), received_on: on,
      ...(tds ? { tds_financial_year: fy, tds_quarter: Number(quarter) } : {}) });
  }

  function record() {
    const body = asking;
    if (!body) return;
    setSaid(null);
    void write.run(async () => {
      const res = await fetchPayment(labId, body);
      const out = res.body;
      setAsking(null);
      setLast({ id: out.payment_id, amount_paise: out.amount_paise });
      setSaid(res.status === 200
        ? M.already(out.payment_id, formatPaise(out.amount_paise), formatDateOnly(out.received_on), out.reference)
        : M.recorded(formatPaise(out.amount_paise), out.reference));
      onDone();
    });
  }

  const abhaShaped = write.error?.code === 'IDENTIFIER_IN_TEXT';
  const failure = abhaShaped ? M.abhaShaped : write.error;
  return (
    <section aria-labelledby="payment">
      <h2 id="payment">{M.paymentTitle}</h2>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={M.amount} hint={M.amountHint} required error={errors.amount}>
          {(p) => <input {...p} value={amount} inputMode="decimal" onChange={(e) => setAmount(e.target.value)} />}
        </Field>
        <Field label={M.method}>
          {(p) => <select {...p} value={method} onChange={(e) => setMethod(e.target.value as Method)}>
            {METHODS.map((m) => <option key={m} value={m}>{M.methods[m]}</option>)}
          </select>}
        </Field>
        <Field label={M.reference} hint={M.referenceHint} required error={errors.reference}>
          {(p) => <input {...p} value={reference} className="mono" maxLength={64} autoComplete="off" onChange={(e) => setReference(e.target.value)} />}
        </Field>
        <Field label={M.receivedOn} required error={errors.on}>{(p) => <input {...p} type="date" value={on} onChange={(e) => setOn(e.target.value)} />}</Field>
        {tds ? (
          <>
            <Field label={M.fy} required error={errors.fy}>{(p) => <input {...p} value={fy} maxLength={7} onChange={(e) => setFy(e.target.value)} />}</Field>
            <Field label={M.quarter} required error={errors.quarter}>
              {(p) => <select {...p} value={quarter} onChange={(e) => setQuarter(e.target.value)}>
                <option value="">—</option>{[1, 2, 3, 4].map((q) => <option key={q} value={q}>{M.quarters[q]}</option>)}
              </select>}
            </Field>
          </>
        ) : null}
        <button type="submit" className="primary" disabled={write.busy}>{M.record}</button>
      </form>
      {said ? <p role="status" className="notice tone-ok" data-testid="payment-said"><Icon name="check" /> {said}</p> : null}
      {asking ? null : abhaShaped ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{M.abhaShaped}</p></div>
        : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking !== null} title={M.payConfirmTitle} confirmLabel={M.payConfirm} busy={write.busy}
        onConfirm={record} onCancel={() => setAsking(null)} error={failure}>
        {asking ? (
          <>
            <p><strong>{M.payConfirmAmount(formatPaise(asking.amount_paise), paiseInWords(asking.amount_paise))}</strong></p>
            <p>{M.payConfirmBody(M.methods[asking.method] ?? asking.method, asking.reference, formatDateOnly(asking.received_on),
              labId)}</p>
            {asking.tds_financial_year ? <p>{asking.tds_financial_year} {M.quarterShort(asking.tds_quarter ?? 0)}</p> : null}
          </>
        ) : null}
      </ConfirmDialog>
      {last ? <ReverseForm key={last.id} known={last} onDone={onDone} /> : <ReverseForm onDone={onDone} />}
    </section>
  );
}

/**
 * The payments route answers 201 for a new payment and 200 for the same payment already recorded — the page must tell
 * them apart, so this one call reads the status (the shared client returns only the body).
 */
async function fetchPayment(labId: string, body: unknown): Promise<{ status: number; body: Op['PaymentOut'] }> {
  let status = 201;
  const out = await api<Op['PaymentOut']>('POST', apiPath`/api/v1/admin/billing/labs/${labId}/payments`,
    { body, onStatus: (s: number) => { status = s; } });
  return { status, body: out };
}

export function TdsHolds({ labId, onChanged }: { labId: string; onChanged(): void }) {
  const list = useApi<Op['TdsAwaitedListOut']>((signal) => api('GET', apiPath`/api/v1/admin/billing/labs/${labId}/tds-awaited`,
    { signal }), [labId]);
  const [amount, setAmount] = useState('');
  const [fy, setFy] = useState('');
  const [quarter, setQuarter] = useState('');
  const [errors, setErrors] = useState<{ amount?: string; fy?: string; quarter?: string }>({});
  const [cancelling, setCancelling] = useState<Op['TdsAwaitedOut'] | null>(null);
  const create = useIntentKey();
  const cancelIntent = useIntentKey();
  const lost = useLostAnswer<{ fy: string; q: number; amount: string }>();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    const paise = rupees(amount);
    // Each problem on its own field (UX-25).
    const next: typeof errors = {};
    if (paise === null) next.amount = M.amountInvalid;
    if (!FY.test(fy)) next.fy = fy ? M.fyInvalid : M.tdsNeeds;
    if (!quarter) next.quarter = M.quarterNeeded;
    setErrors(next);
    if (Object.keys(next).length > 0 || paise === null) return;
    const body = { amount_paise: paise, financial_year: fy, quarter: Number(quarter) };
    // A changed hold after a lost answer is held once with a warning (API2-29).
    if (!lost.maySend(body)) return;
    const what = { fy, q: Number(quarter), amount: formatPaise(paise) };
    void write.run(async () => {
      try {
        await create.run({ labId, ...body }, (idempotencyKey) => api('POST',
          apiPath`/api/v1/admin/billing/labs/${labId}/tds-awaited`, { body, idempotencyKey }));
      } catch (err) { lost.settle(body, what, err); throw err; }
      lost.settle(body, what);
      setAmount('');
      list.reload();
      onChanged();
    });
  }

  function cancel() {
    const hold = cancelling;
    if (!hold) return;
    void write.run(async () => {
      await cancelIntent.run({ cancel: hold.tds_awaited_id }, (idempotencyKey) => api('POST',
        apiPath`/api/v1/admin/billing/tds-awaited/${hold.tds_awaited_id}/cancel`, { idempotencyKey }));
      setCancelling(null);
      list.reload();
      onChanged();
    });
  }

  return (
    <section aria-labelledby="tds">
      <h2 id="tds">{M.tdsTitle}</h2>
      <p className="hint">{M.tdsHint}</p>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={M.amount} required error={errors.amount}>{(p) => <input {...p} value={amount} inputMode="decimal" onChange={(e) => setAmount(e.target.value)} />}</Field>
        <Field label={M.fy} required error={errors.fy}>{(p) => <input {...p} value={fy} maxLength={7} onChange={(e) => setFy(e.target.value)} />}</Field>
        <Field label={M.quarter} required error={errors.quarter}>
          {(p) => <select {...p} value={quarter} onChange={(e) => setQuarter(e.target.value)}>
            <option value="">—</option>{[1, 2, 3, 4].map((q) => <option key={q} value={q}>{M.quarters[q]}</option>)}
          </select>}
        </Field>
        <button type="submit" disabled={write.busy}>{M.tdsCreate}</button>
      </form>
      {lost.warning !== null ? <div role="alert" className="notice tone-warning"><Icon name="alert" />
        <p>{M.tdsLost(lost.warning.fy, lost.warning.q, lost.warning.amount)}</p></div> : null}
      {cancelling ? null : <ErrorNotice error={write.error} />}
      <h3>{M.tdsList}</h3>
      <StateView result={list} empty={<p>{M.tdsNone}</p>}>
        {(data) => (
          <div className="table-wrap">
            <table>
              <thead><tr>{[M.tCols.fy, M.tCols.q, M.tCols.amount, M.tCols.held, M.tCols.until, M.tCols.state].map((h) => <th key={h} scope="col">{h}</th>)}
                <th scope="col"><span className="sr-only">{M.tdsCancelConfirm}</span></th></tr></thead>
              <tbody>{data.items.map((h) => (
                <tr key={h.tds_awaited_id}>
                  <td>{h.financial_year}</td><td>{M.quarterShort(h.quarter)}</td><td>{formatPaise(h.amount_paise)}</td>
                  <td>{formatPaise(h.tds_held_paise ?? 0)}</td><td>{formatDateOnly(h.held_until)}</td>
                  <td>{h.cancelled ? M.tdsCancelled : M.tdsLive}</td>
                  <td>{h.cancelled ? null : <button type="button" disabled={write.busy}
                    onClick={() => { write.setError(null); setCancelling(h); }}>{M.tdsCancel(h.financial_year, h.quarter)}</button>}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </StateView>
      <ConfirmDialog open={cancelling !== null} title={M.tdsCancelConfirm} confirmLabel={OT.actions.confirm} danger busy={write.busy}
        onConfirm={cancel} onCancel={() => setCancelling(null)} error={write.error}>
        {cancelling ? <p><strong>{M.tdsCancelHold(cancelling.financial_year, cancelling.quarter,
          formatPaise(cancelling.amount_paise))}</strong></p> : null}
        <p>{M.tdsCancelBody}</p>
      </ConfirmDialog>
    </section>
  );
}
