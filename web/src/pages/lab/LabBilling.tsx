/**
 * The lab's own billing (plan WEB A19; LAB_ADMIN — the API refuses LAB_STAFF: backend/app/billing/router_lab.py
 * require_lab_admin). Reads GET /api/v1/lab/billing/summary|statements|statements/{id}|payments|usage; the one write is
 * PUT /lab/billing/profile {gstin} (the server checks shape, checksum and that its state is the lab's address state —
 * its refusal is shown as sent). Money is integer paise shown as ₹12,34,567.89; months never pass through a Date.
 * Nothing is paid on this page (plan 07: no payment provider).
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatPaise } from '../../format/money';
import { formatDateOnly } from '../../format/time';
import { LT } from '../../text/lab';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { asApiError, messageOf, useWrite } from '../../ui/useWrite';

const B = LT.billing;
const GSTIN = /^[0-9A-Z]{15}$/;
const STAGE_TONE: Record<string, 'ok' | 'info' | 'warning' | 'critical'> = {
  CLEAR: 'ok', DUE: 'info', OVERDUE: 'warning', PAST_GRACE: 'critical',
};

/** "2027-01" → "Jan 2027" (a month never passes through a Date). */
export function monthWords(m: string): string {
  const d = formatDateOnly(`${m}-01`);
  return d.split(' ').slice(1).join(' ') || m;
}

/** A GST rate in basis points as words: 1800 → "18%", 250 → "2.5%". */
export function rateWords(bp: number): string {
  return `${(bp / 100).toFixed(2).replace(/\.?0+$/, '')}%`;
}

function Summary({ s }: { s: Schemas['BillingSummaryOut'] }) {
  const tone = STAGE_TONE[s.billing_stage] ?? 'info';
  return (
    <section aria-labelledby="summary" data-testid="billing-summary">
      <h2 id="summary">{B.summaryTitle}</h2>
      <dl className="facts">
        <dt>{B.plan}</dt><dd>{B.plans[s.billing_plan] ?? s.billing_plan}</dd>
        {s.plan_monthly_paise !== null ? <><dt>{B.monthly}</dt><dd className="mono">{formatPaise(s.plan_monthly_paise)}</dd></> : null}
        <dt>{B.orderFee}</dt>
        <dd>{s.order_fee_paise ? <span className="mono">{formatPaise(s.order_fee_paise)}</span> : B.noFee}</dd>
        <dt>{B.balance}</dt>
        <dd><span className="mono">{formatPaise(Math.abs(s.balance_paise))}</span>{' '}
          <span>{s.balance_paise < 0 ? B.credit : s.balance_paise > 0 ? B.owed : ''}</span></dd>
        <dt>{B.stage}</dt>
        <dd><span className={`badge tone-${tone}`}><Icon name={tone === 'ok' ? 'check' : tone === 'info' ? 'info' : 'alert'} />{B.stages[s.billing_stage] ?? s.billing_stage}</span></dd>
        {s.oldest_unpaid_due_on ? <><dt>{B.oldestDue}</dt><dd>{formatDateOnly(s.oldest_unpaid_due_on)}</dd></> : null}
      </dl>
      {s.trial_until ? <p className="notice tone-info"><Icon name="info" /> {B.trialUntil(monthWords(s.trial_until))}</p> : null}
      <p>{s.gst_rate_bp !== null ? B.beforeGst(rateWords(s.gst_rate_bp)) : B.beforeGstNoRate}</p>
      {s.price_list_version !== null ? <p className="muted">{B.priceList(s.price_list_version)}</p> : null}
      {s.tds_held_paise > 0 && s.tds_held_until ? (
        <p className="notice tone-info"><Icon name="info" /> {B.tdsHeld(formatPaise(s.tds_held_paise), formatDateOnly(s.tds_held_until))}</p>
      ) : null}
      {s.credit_explanation ? <p className="notice tone-info"><Icon name="info" /> {s.credit_explanation}</p> : null}
      {s.next_billing_plan && s.next_billing_plan_from ? (
        <p>{B.nextPlan(B.plans[s.next_billing_plan] ?? s.next_billing_plan, monthWords(s.next_billing_plan_from))}</p>
      ) : null}
      {s.next_price_list_version !== null && s.next_price_list_from ? (
        <>
          <p>{B.nextPrices(s.next_price_list_version, monthWords(s.next_price_list_from))}</p>
          {s.next_plan_monthly_paise !== null ? (
            <p>{B.nextPricesPlan}: <span className="mono">{formatPaise(s.next_plan_monthly_paise)}</span></p>
          ) : null}
        </>
      ) : null}
      <p className="notice tone-info"><Icon name="info" /> {B.nothingOnline}</p>
    </section>
  );
}

function Gstin({ s, onSaved }: { s: Schemas['BillingSummaryOut']; onSaved: () => void }) {
  const [text, setText] = useState(s.gstin ?? '');
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const write = useWrite();
  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved(false);
    const gstin = text.trim().toUpperCase();
    if (gstin !== '' && !GSTIN.test(gstin)) { setError(B.gstinShape); return; }
    setError(null);
    void write.run(async () => {
      try {
        await api<Schemas['BillingProfileOut']>('PUT', '/api/v1/lab/billing/profile', { body: { gstin: gstin || null } });
      } catch (err) {
        const refused = asApiError(err);
        if (refused.field === 'gstin') { setError(messageOf(refused)); return; }
        throw refused;
      }
      setSaved(true);
      onSaved();
    });
  }
  return (
    <form noValidate onKeyDown={noImplicitSubmit} onSubmit={submit} aria-labelledby="gst">
      <h2 id="gst">{B.gstTitle}</h2>
      <p className="hint">{B.gstExplain}</p>
      <p>{s.gstin ? B.gstinNow(s.gstin) : B.noGstin}</p>
      {s.place_of_supply_state ? <p>{B.placeOfSupply}: {s.place_of_supply_state}</p> : null}
      <Field label={B.gstin} hint={B.gstinHint} error={error}>
        {(p) => <input {...p} className="mono" maxLength={15} autoCapitalize="characters" value={text}
          onChange={(e) => setText(e.target.value)} />}
      </Field>
      <ErrorNotice error={write.error} />
      {saved ? <p role="status" className="notice tone-ok"><Icon name="check" /> {B.gstinSaved}</p> : null}
      <button type="submit" className="primary" disabled={write.busy}>{B.saveGstin}</button>
    </form>
  );
}

function Party({ label, p }: { label: string; p: Schemas['PartyOut'] }) {
  return (
    <div className="party"><strong>{label}</strong>
      <p dir="auto">{p.name ?? ''}</p><p dir="auto">{p.address ?? ''}</p>
      {p.gstin ? <p className="mono">GSTIN {p.gstin}</p> : null}{p.state ? <p>{p.state}</p> : null}
    </div>
  );
}

function Statement({ id }: { id: string }) {
  const read = useApi<Schemas['StatementOut']>((signal) => api('GET', apiPath`/api/v1/lab/billing/statements/${id}`,
    { signal }), [id], { isEmpty: () => false });
  return (
    <StateView result={read}>
      {(s) => (
        <article className="statement" data-testid="statement" aria-label={`${B.kinds[s.document_kind] ?? s.document_kind} ${s.invoice_no ?? B.noNumber}`}>
          {s.trial ? <p className="notice tone-info">{B.trial}</p> : null}
          <div className="parties"><Party label={B.supplier} p={s.supplier} /><Party label={B.recipient} p={s.recipient} /></div>
          <dl className="facts">
            <dt>{B.plan}</dt><dd>{B.plans[s.billing_plan] ?? s.billing_plan} ({B.priceList(s.price_list_version)})</dd>
            <dt>{B.placeOfSupply}</dt>
            <dd>{s.place_of_supply_state ? B.placeOfSupplyCode(s.place_of_supply_state, s.place_of_supply_code) : '—'}</dd>
            <dt>{B.reverseCharge}</dt><dd>{s.reverse_charge ? B.yes : B.no}</dd>
            <dt>{B.sac}</dt><dd className="mono">{s.sac_code}</dd>
            <dt>{B.sCols.issued}</dt><dd>{formatDateOnly(s.issued_on)}</dd>
            <dt>{B.sCols.due}</dt><dd>{s.due_on ? formatDateOnly(s.due_on) : '—'}</dd>
          </dl>
          <div className="table-wrap"><table>
            <caption className="sr-only">{B.lCols.item}</caption>
            <thead><tr><th scope="col">{B.lCols.item}</th><th scope="col">{B.lCols.description}</th>
              <th scope="col">{B.lCols.qty}</th><th scope="col">{B.lCols.unit}</th><th scope="col">{B.lCols.amount}</th></tr></thead>
            <tbody>{s.lines.map((l) => (
              <tr key={l.item}><td>{B.lines[l.item] ?? l.item}</td><td dir="auto">{l.description}</td><td>{l.quantity}</td>
                <td className="mono">{formatPaise(l.unit_paise)}</td><td className="mono">{formatPaise(l.amount_paise)}</td></tr>
            ))}</tbody>
          </table></div>
          <dl className="facts totals" data-testid="tax-heads">
            <dt>{B.taxable}</dt><dd className="mono">{formatPaise(s.taxable_paise)}</dd>
            {s.cgst_paise || s.sgst_paise ? (
              <>
                <dt>{B.cgst} {rateWords(s.cgst_rate_bp)}</dt><dd className="mono">{formatPaise(s.cgst_paise)}</dd>
                <dt>{B.sgst} {rateWords(s.sgst_rate_bp)}</dt><dd className="mono">{formatPaise(s.sgst_paise)}</dd>
              </>
            ) : null}
            {s.igst_paise ? <><dt>{B.igst} {rateWords(s.igst_rate_bp)}</dt><dd className="mono">{formatPaise(s.igst_paise)}</dd></> : null}
            <dt>{B.total}</dt><dd className="mono"><strong>{formatPaise(s.total_paise)}</strong></dd>
          </dl>
          {s.credit_notes.length > 0 ? (
            <>
              <h4>{B.creditNotes}</h4>
              <ul data-testid="credit-notes">{s.credit_notes.map((c) => (
                <li key={c.credit_note_no}>
                  {B.creditNote(B.cnKinds[c.credit_note_kind] ?? c.credit_note_kind, c.credit_note_no, formatDateOnly(c.issued_on))}:{' '}
                  {B.total} {formatPaise(c.total_paise)} ({B.taxable} {formatPaise(c.taxable_paise)}, {B.cgst}{' '}
                  {formatPaise(c.cgst_paise)}, {B.sgst} {formatPaise(c.sgst_paise)}, {B.igst} {formatPaise(c.igst_paise)},{' '}
                  {B.roundOff} {formatPaise(c.round_off_paise)})
                </li>
              ))}</ul>
            </>
          ) : null}
        </article>
      )}
    </StateView>
  );
}

function Statements() {
  const list = useApi<Schemas['StatementsOut']>((signal) => api('GET', '/api/v1/lab/billing/statements', { signal }), []);
  const [open, setOpen] = useState<string | null>(null);
  return (
    <section aria-labelledby="statements">
      <h2 id="statements">{B.statementsTitle}</h2>
      <StateView result={list} empty={<p>{B.noStatements}</p>}>
        {(data) => (
          <>
            <div className="table-wrap"><table>
              <caption className="sr-only">{B.statementsTitle}</caption>
              <thead><tr>{[B.sCols.kind, B.sCols.no, B.sCols.month, B.sCols.issued, B.sCols.due, B.sCols.total, B.sCols.open]
                .map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
              <tbody>{data.items.map((s) => {
                const kind = B.kinds[s.document_kind] ?? s.document_kind;
                const name = `${kind} ${s.invoice_no ?? monthWords(s.billing_month)}`;
                return (
                  <tr key={s.statement_id}>
                    <td>{kind}</td><td className="mono">{s.invoice_no ?? B.noNumber}</td><td>{monthWords(s.billing_month)}</td>
                    <td>{formatDateOnly(s.issued_on)}</td><td>{s.due_on ? formatDateOnly(s.due_on) : '—'}</td>
                    <td className="mono">{formatPaise(s.total_paise)}</td>
                    <td>
                      <button type="button" aria-expanded={open === s.statement_id}
                        onClick={() => setOpen(open === s.statement_id ? null : s.statement_id)}>
                        {open === s.statement_id ? B.hide : B.open(name)}
                      </button>
                    </td>
                  </tr>
                );
              })}</tbody>
            </table></div>
            {open ? <Statement id={open} /> : null}
          </>
        )}
      </StateView>
    </section>
  );
}

function Payments() {
  const list = useApi<Schemas['LabPaymentsOut']>((signal) => api('GET', '/api/v1/lab/billing/payments', { signal }), []);
  return (
    <section aria-labelledby="payments">
      <h2 id="payments">{B.paymentsTitle}</h2>
      <StateView result={list} empty={<p>{B.noPayments}</p>}>
        {(data) => (
          <div className="table-wrap"><table>
            <caption className="sr-only">{B.paymentsTitle}</caption>
            <thead><tr>{[B.pCols.kind, B.pCols.amount, B.pCols.method, B.pCols.reference, B.pCols.received, B.pCols.tds]
              .map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
            <tbody>{data.items.map((p) => (
              <tr key={p.payment_id}>
                <td>{B.paymentKinds[p.payment_kind] ?? p.payment_kind}
                  {p.reversal_reason ? ` (${B.reversalReasons[p.reversal_reason] ?? p.reversal_reason})` : ''}</td>
                <td className="mono">{formatPaise(p.amount_paise)}</td>
                <td>{B.methods[p.method] ?? p.method}</td>
                <td className="mono">{p.reference}</td>
                <td>{formatDateOnly(p.received_on)}</td>
                <td>{p.tds_financial_year && p.tds_quarter ? B.tdsPeriod(p.tds_financial_year, p.tds_quarter) : ''}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </StateView>
    </section>
  );
}

function Usage() {
  const read = useApi<Schemas['UsageOut']>((signal) => api('GET', '/api/v1/lab/billing/usage', { signal }), [],
    { isEmpty: () => false });
  return (
    <section aria-labelledby="usage">
      <h2 id="usage">{B.usageTitle}</h2>
      <StateView result={read}>
        {(u) => (
          <>
            <p className="muted">{B.usageMonth(monthWords(u.billing_month))}</p>
            <ul>{Object.entries(u.usage_counts).map(([type, n]) => (
              <li key={type}>{`${B.usageTypes[type] ?? type}: ${n}`}</li>
            ))}</ul>
          </>
        )}
      </StateView>
    </section>
  );
}

export default function LabBilling({ title }: { title: string }) {
  const summary = useApi<Schemas['BillingSummaryOut']>((signal) => api('GET', '/api/v1/lab/billing/summary', { signal }),
    [], { isEmpty: () => false });
  return (
    <PageFrame title={title}>
      <StateView result={summary}>
        {(s) => (
          <>
            <Summary s={s} />
            <Gstin s={s} onSaved={summary.reload} />
          </>
        )}
      </StateView>
      <Statements />
      <Payments />
      <Usage />
    </PageFrame>
  );
}
