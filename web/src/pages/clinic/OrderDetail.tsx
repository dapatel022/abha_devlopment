/**
 * The clinic's order page (`/orders/:id`; plan WEB A12, consumes B7). GET /api/v1/orders/{id} only — opening the order
 * NEVER reads its results (W-1, E-7): every outstanding flag comes from `open_flags`, and the results sit behind the
 * "Show results" press (ResultsPanel). Shown: the patient and order header (urgency in words + icon), every open flag,
 * the patient's details as MASKS only, the timeline in `seq` order (door, who, IST), each send with its choice
 * evidence and its price snapshot, the ABHA status (AbhaPanel).
 * Actions follow `viewer_actions` (B7: computed by the server from the checks the action routes use) — "seeing is not
 * acting" (amendments-orders §9): a colleague's order shows no Cancel/Resend and says who can. Cancel only before the
 * sample (states.CANCELLABLE), with a reason, asked first; resend offers a results link when results exist; 429 says
 * the daily limit; 409 ORDER_STATE_CONFLICT re-reads the order.
 */
import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router';
import { api, serverNow } from '../../api/client';
import { apiPath, isUuid } from '../../api/path';
import type { CancelReason, Schemas } from '../../api/types';
import { formatDateOnly } from '../../format/time';
import { formatPaise } from '../../format/money';
import { ATTENTION_TEXT } from '../../text/attention';
import { CO } from '../../text/clinicOrder';
import { CANCEL_REASON_TEXT, DECLINE_REASON_TEXT, RECOLLECTION_REASON_TEXT, RELEASE_REASON_TEXT } from '../../text/reasons';
import { STATUS_TEXT } from '../../text/statuses';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { IndiaTime } from '../../ui/IndiaTime';
import { OrderReference } from '../../ui/OrderCode';
import { PageFrame } from '../../ui/PageFrame';
import { PersonName } from '../../ui/PersonName';
import { StateView } from '../../ui/StateView';
import { StatusBadge } from '../../ui/StatusBadge';
import { TestName } from '../../ui/TestName';
import { UrgencyBadge } from '../../ui/UrgencyBadge';
import { useApi } from '../../ui/useApi';
import { asApiError, useWrite } from '../../ui/useWrite';
import type { ApiError } from '../../api/errors';
import { formatOrderCode } from '../../format/codes';
import { useReportCriticalOpen } from '../../shell/criticalOpen';
import { ChangedBanner } from '../../ui/ChangedBanner';
import { CriticalPanel } from '../../ui/CriticalPanel';
import { usePoll, type BackgroundRoute } from '../../ui/usePoll';
import { AbhaPanel } from './AbhaPanel';
import { orderResultsMarker, ResultsPanel, useResultsOnPress, type ResultsRead } from './ResultsPanel';
import { resendPurpose } from './resendStates';

type Order = Schemas['OrderOut'];
const CANCELLABLE = new Set<Schemas['OrderStatus']>(['AWAITING_PATIENT_CHOICE', 'AWAITING_PATIENT_CONFIRMATION', 'SENT', 'ACCEPTED']);
const ENDED = new Set<Schemas['OrderStatus']>(['CANCELLED', 'EXPIRED', 'CLOSED_NOT_PERFORMED']);
const CANCEL_REASONS = Object.keys(CANCEL_REASON_TEXT) as CancelReason[];

export function ageSex(p: Schemas['PatientOut']): string {
  const age = p.age_years !== null && p.age_years !== undefined ? CO.age(p.age_years)
    : p.birth_date ? CO.born(formatDateOnly(p.birth_date)) : '';
  return CO.ageSex(age, CO.sexes[p.sex] ?? p.sex);
}

function Header({ o }: { o: Order }) {
  return (
    <section className="patient-header" data-testid="order-header" aria-label={CO.facts.status}>
      <h2><PersonName name={o.patient.full_name} /></h2>
      <span>{ageSex(o.patient)}</span>
      <OrderReference value={o.short_ref} />
      <StatusBadge status={o.status} />
      <UrgencyBadge urgency={o.urgency} />
    </section>
  );
}

function Flags({ flags }: { flags: Schemas['Attention'][] }) {
  return (
    <section aria-labelledby="flags-title" data-testid="open-flags">
      <h2 id="flags-title">{CO.flagsTitle}</h2>
      {flags.length === 0 ? <p className="muted">{CO.noFlags}</p> : (
        <ul className="plain-list">
          {flags.map((f) => (
            <li key={f} className={`notice tone-${f === 'CRITICAL_RESULT' ? 'critical' : 'warning'}`}>
              <Icon name={f === 'CRITICAL_RESULT' ? 'critical' : 'alert'} />{ATTENTION_TEXT[f]}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Facts({ o }: { o: Order }) {
  const F = CO.facts;
  return (
    <>
      <div data-testid="order-patient">
        <dl className="facts">
          {o.patient.ref ? <><dt>{F.patientRef}</dt><dd className="mono">{o.patient.ref}</dd></> : null}
          <dt>{F.phone}</dt><dd className="mono">{o.patient.phone_mask}</dd>
          <dt>{F.abha}</dt><dd className="mono">{o.patient.abha_mask ?? CO.abha.none}</dd>
          {o.patient.abha_address_mask ? <><dt>{F.abhaAddress}</dt><dd className="mono">{o.patient.abha_address_mask}</dd></> : null}
        </dl>
        <p className="hint">{CO.masksOnly}</p>
      </div>
      <dl className="facts">
        <dt>{F.doctor}</dt><dd>{o.doctor ? <PersonName name={o.doctor.full_name} /> : '—'}</dd>
        <dt>{F.lab}</dt><dd>{o.lab ? o.lab.name : F.noLab}</dd>
        {o.suggested_lab ? <><dt>{F.suggested}</dt><dd>{o.suggested_lab.name}</dd></> : null}
        <dt>{F.created}</dt><dd><IndiaTime iso={o.created_at} /></dd>
        <dt>{F.tests}</dt><dd>{o.tests.map((t, i) => <span key={t.code}>{i > 0 ? ', ' : ''}<TestName code={t.code} name={t.name} /></span>)}</dd>
        {o.clinical_note ? <><dt>{F.note}</dt><dd dir="auto">{o.clinical_note}</dd></> : null}
        {o.fasting ? <><dt>{F.fasting}</dt><dd>{CO.triState[o.fasting]}</dd></> : null}
        {o.pregnancy ? <><dt>{F.pregnancy}</dt><dd>{CO.pregnancy[o.pregnancy]}</dd></> : null}
        {o.lmp_date ? <><dt>{F.lmp}</dt><dd>{formatDateOnly(o.lmp_date)}</dd></> : null}
        <dt>{F.entered}</dt><dd>{CO.doors[o.door] ?? o.door}</dd>
        {o.cancel_reason ? <><dt>{F.cancelReason}</dt><dd>{CANCEL_REASON_TEXT[o.cancel_reason]}</dd></> : null}
      </dl>
    </>
  );
}

function Timeline({ events }: { events: Schemas['EventOut'][] }) {
  const sorted = [...events].sort((a, b) => a.seq - b.seq);
  const T = CO.tCols;
  return (
    <section aria-labelledby="timeline-title">
      <h2 id="timeline-title">{CO.timelineTitle}</h2>
      <div className="table-wrap"><table>
        <caption className="sr-only">{CO.timelineCaption}</caption>
        <thead><tr><th scope="col">{T.seq}</th><th scope="col">{T.when}</th><th scope="col">{T.what}</th>
          <th scope="col">{T.by}</th><th scope="col">{T.through}</th></tr></thead>
        <tbody>{sorted.map((e) => (
          <tr key={e.seq}>
            <td>{e.seq}</td>
            <td><IndiaTime iso={e.at} /></td>
            <td>
              {CO.events[e.kind] ?? e.kind}
              {e.kind === 'STATUS_CHANGED' ? <>: {e.from_status ? CO.statusFromTo(STATUS_TEXT[e.from_status].label,
                STATUS_TEXT[e.to_status].label) : STATUS_TEXT[e.to_status].label}</> : null}
              {e.reason ? <> ({CO.reasons[e.reason] ?? e.reason})</> : null}
              {e.recollection_reason ? <> ({RECOLLECTION_REASON_TEXT[e.recollection_reason]})</> : null}
              {e.note ? <> — <span dir="auto">{e.note}</span></> : null}
            </td>
            <td>{CO.actors[e.actor_type] ?? e.actor_type}</td>
            <td>{CO.doors[e.door] ?? e.door}</td>
          </tr>
        ))}</tbody>
      </table></div>
    </section>
  );
}

function Sends({ sends, names }: { sends: Schemas['SendOut'][]; names: Record<string, string> }) {
  const F = CO.sendFacts;
  return (
    <section aria-labelledby="sends-title">
      <h2 id="sends-title">{CO.sendsTitle}</h2>
      {sends.map((s) => (
        <article key={s.seq_no} className="op-box" data-testid={`send-${s.seq_no}`} aria-label={CO.sendTitle(s.seq_no, s.lab.name)}>
          <h3>{CO.sendTitle(s.seq_no, s.lab.name)}</h3>
          <dl className="facts">
            <dt>{F.how}</dt><dd>{CO.modes[s.choice_mode] ?? s.choice_mode}</dd>
            <dt>{F.chosenBy}</dt><dd>{CO.chosenBy[s.chosen_by] ?? s.chosen_by}</dd>
            <dt>{F.evidence}</dt><dd>{CO.evidence[s.evidence] ?? s.evidence}</dd>
            <dt>{F.recordedBy}</dt><dd>{CO.actors[s.evidence_actor_type] ?? s.evidence_actor_type}</dd>
            <dt>{F.sent}</dt><dd><IndiaTime iso={s.sent_at} /></dd>
            <dt>{F.ended}</dt><dd>{s.ended_at ? <><IndiaTime iso={s.ended_at} />{s.end_reason ? ` — ${CO.ends[s.end_reason]}` : ''}</> : CO.stillOpen}</dd>
            {s.decline_reason ? <><dt>{F.why}</dt><dd>{DECLINE_REASON_TEXT[s.decline_reason]}</dd></> : null}
            {s.release_reason ? <><dt>{F.why}</dt><dd>{RELEASE_REASON_TEXT[s.release_reason]}</dd></> : null}
            {s.decline_note || s.release_note ? <><dt>{F.labNote}</dt><dd dir="auto">{s.decline_note ?? s.release_note}</dd></> : null}
            {s.recollections > 0 ? <><dt>{F.recollections}</dt><dd>{s.recollections}{s.recollection_reason
              ? ` — ${RECOLLECTION_REASON_TEXT[s.recollection_reason]}` : ''}</dd></> : null}
          </dl>
          <h4>{F.prices}</h4>
          <ul className="plain-list">
            {s.prices.map((p) => <li key={p.code}>{names[p.code] ?? p.code}: <span className="mono">{formatPaise(p.price_paise)}</span></li>)}
            <li><strong>{F.total}: <span className="mono">{formatPaise(s.total_price_paise)}</span></strong></li>
          </ul>
        </article>
      ))}
    </section>
  );
}

function Actions({ o, onChanged }: { o: Order; onChanged: () => void }) {
  const may = o.viewer_actions;
  const [cancelling, setCancelling] = useState(false);
  const [reason, setReason] = useState<CancelReason>('OTHER');
  const [resending, setResending] = useState(false);
  const [sent, setSent] = useState(false);
  const [problem, setProblem] = useState<string | ApiError | null>(null);
  // Z-3 / UX2-5: a refusal that re-reads the order is said OUTSIDE the dialog it closes, and kept through the re-read.
  const [outcome, setOutcome] = useState<string | null>(null);
  const outcomeRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (outcome) outcomeRef.current?.focus(); }, [outcome]);
  const write = useWrite();
  // Z-9: the one link the route would send now (resendStates.ts, pinned against the backend's rule).
  const purpose = resendPurpose(o.status, o.results?.report_count ?? 0);

  function cancel() {
    setProblem(null);
    setOutcome(null);
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/orders/${o.id}/cancel`, { body: { reason } });
      } catch (e) {
        const err = asApiError(e);
        if (err.code === 'ORDER_STATE_CONFLICT') {
          setCancelling(false);
          setOutcome(CO.notCancelled(CO.notCancelledChanged));
          onChanged();
          return;
        }
        setProblem(err);
        return;
      }
      setCancelling(false);
      onChanged();
    });
  }
  function resend() {
    setProblem(null);
    setOutcome(null);
    setSent(false);
    if (!purpose) return;
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/orders/${o.id}/resend-link`, { body: { purpose } });
      } catch (e) {
        // A 409 maps by its CODE, in the API's words — never "this order changed" (API2-2); a state conflict re-reads.
        const err = asApiError(e);
        if (err.status === 429) { setProblem(CO.resendLimit); return; }
        if (err.code === 'ORDER_STATE_CONFLICT') { setResending(false); setOutcome(err.message); onChanged(); return; }
        setProblem(err);
        return;
      }
      setResending(false);
      setSent(true);
    });
  }

  if (may && !may.may_cancel && !may.may_resend) {
    return (
      <section aria-labelledby="actions-title">
        <h2 id="actions-title">{CO.actionsTitle}</h2>
        <p className="notice tone-info"><Icon name="info" /> {o.doctor ? CO.notYours(o.doctor.full_name) : CO.notYoursNoDoctor}</p>
      </section>
    );
  }
  if (ENDED.has(o.status)) return null;
  return (
    <section aria-labelledby="actions-title">
      <h2 id="actions-title">{CO.actionsTitle}</h2>
      <div className="toolbar">
        {may?.may_cancel !== false && CANCELLABLE.has(o.status) ? (
          <button type="button" onClick={() => { setProblem(null); setCancelling(true); }}>{CO.cancel}</button>
        ) : null}
        {may?.may_resend !== false && purpose ? (
          <button type="button" onClick={() => { setProblem(null); setOutcome(null); setResending(true); }}>
            {CO.resend}
          </button>
        ) : null}
      </div>
      {may?.may_cancel !== false && !CANCELLABLE.has(o.status) ? <p className="hint">{CO.cancelOnlyBeforeSample}</p> : null}
      {may?.may_resend !== false && !purpose ? <p className="hint">{CO.noLinkNow}</p> : null}
      {outcome ? (
        <div ref={outcomeRef} tabIndex={-1} role="alert" className="notice tone-warning"><Icon name="alert" /><p>{outcome}</p></div>
      ) : null}
      {sent ? <p role="status" className="notice tone-ok"><Icon name="check" /> {CO.resendSent}</p> : null}
      <ConfirmDialog open={cancelling} danger title={CO.cancelTitle(formatOrderCode(o.short_ref), o.patient.full_name)} confirmLabel={CO.cancelConfirm}
        busy={write.busy} onConfirm={cancel} onCancel={() => setCancelling(false)} error={problem}>
        <p>{CO.cancelBody}</p>
        <Field label={CO.cancelReason} required>
          {(p) => (
            <select {...p} value={reason} onChange={(e) => setReason(e.target.value as CancelReason)}>
              {CANCEL_REASONS.map((r) => <option key={r} value={r}>{CANCEL_REASON_TEXT[r]}</option>)}
            </select>
          )}
        </Field>
      </ConfirmDialog>
      <ConfirmDialog open={resending} title={CO.resendTitle} confirmLabel={CO.resendConfirm} busy={write.busy}
        onConfirm={resend} onCancel={() => setResending(false)} error={problem}>
        <p><strong>{CO.forWhom(formatOrderCode(o.short_ref), o.patient.full_name)}</strong></p>
        <p>{CO.resendTo(o.patient.phone_mask)}</p>
        <p>{CO.resendBody}</p>
        {purpose ? <p>{CO.resendWillSend[purpose]}</p> : null}
      </ConfirmDialog>
    </section>
  );
}

/**
 * While the order is open and the tab visible, a patient-free, unaudited `GET /orders/{id}/seq` every 30 s (B7, W-6;
 * usePoll pauses on a hidden tab and stops on 401/403/404). When the order's event sequence or its "critical
 * unacknowledged" state differs from what the page shows: a non-dismissable banner "This order changed since HH:MM IST"
 * with "Reload order" and, when results are open, "Reload results (records your review)". The poll never reads results.
 */
function Changed({ o, readAt, onReloadOrder, results }: {
  o: Order; readAt: string; onReloadOrder: () => void; results: ResultsRead;
}) {
  const path = apiPath`/api/v1/orders/${o.id}/seq` as BackgroundRoute;
  const seq = usePoll<Schemas['OrderSeq']>(path, 30_000, { enabled: true }).data;
  const changed = seq !== undefined && (seq.event_seq !== o.event_seq
    || seq.critical_unacknowledged !== o.critical_unacknowledged);
  if (!changed) return null;
  return (
    <ChangedBanner since={readAt} onReload={onReloadOrder} reloadLabel={CO.reloadOrder}>
      {results.shown ? <button type="button" disabled={results.busy} onClick={results.read}>{CO.results.reload}</button> : null}
    </ChangedBanner>
  );
}

function OrderView({ o, readAt, reload, results }: { o: Order; readAt: string; reload: () => void; results: ResultsRead }) {
  const names = Object.fromEntries(o.tests.map((t) => [t.code, t.name]));
  const alert = o.critical_alert;
  const open = Boolean(alert && !alert.acknowledged_at && !alert.closed_reason);
  useReportCriticalOpen(open);
  return (
    <>
      {/* The change poll restarts with each newly read order (the order stays on screen while it is read again, Z-3). */}
      <Changed key={`${o.event_seq}-${String(o.critical_unacknowledged)}`} o={o} readAt={readAt} onReloadOrder={reload}
        results={results} />
      <Header o={o} />
      {alert ? (
        <CriticalPanel orderId={o.id} alert={alert} results={results.shown?.data ?? null} reading={results.busy}
          onShow={results.read} mayAcknowledge={o.viewer_actions?.may_acknowledge !== false} onAcknowledged={reload}
          forWhom={CO.forWhom(formatOrderCode(o.short_ref), o.patient.full_name)} testNames={names} />
      ) : null}
      <Flags flags={o.open_flags ?? []} />
      <ResultsPanel order={o} results={results} ageSex={ageSex(o.patient)} />
      <Actions o={o} onChanged={reload} />
      <Facts o={o} />
      <Sends sends={o.sends} names={names} />
      <Timeline events={o.events} />
      <AbhaPanel orderId={o.id} mayAct={o.viewer_actions?.may_correct_abha !== false} />
    </>
  );
}

export default function OrderDetail({ title }: { title: string }) {
  const { id = '' } = useParams<{ id: string }>();
  const placed = (useLocation().state as { placed?: string } | null)?.placed;
  const valid = isUuid(id);
  const order = useApi<Order | null>((signal) => (valid
    ? api<Order>('GET', apiPath`/api/v1/orders/${id}`, { signal }) : Promise.resolve(null)), [id],
  { isEmpty: (d) => d === null });
  // Above the order's re-reads: see useResultsOnPress. AA-1: kept only while the order's results marker allows.
  const results = useResultsOnPress(valid ? id : '', order.data ? orderResultsMarker(order.data) : 'none');
  // When the page last read the order: the changed banner's "since".
  const [readAt, setReadAt] = useState(() => new Date(serverNow()).toISOString());
  useEffect(() => { if (order.data) setReadAt(new Date(serverNow()).toISOString()); }, [order.data]);
  return (
    <PageFrame title={title}>
      {placed ? (
        <div role="status" className="notice tone-ok">
          <Icon name="check" /><p>{CO.placed(placed)} <Link to="/orders">{CO.backToOrders}</Link></p>
        </div>
      ) : null}
      <StateView result={order} errorText={{ not_found: CO.notFound }} empty={<p>{CO.notFound}</p>}>
        {(o) => {
          if (!o) return null;
          return <OrderView o={o} readAt={readAt} reload={order.reload} results={results} />;
        }}
      </StateView>
    </PageFrame>
  );
}
