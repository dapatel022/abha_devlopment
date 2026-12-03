/**
 * One order at the lab (`/lab/orders/:id`; plan WEB A15 + A17; A16 adds the report form).
 * Reads: GET /api/v1/lab/orders/{id} (audited — it carries the patient) and GET …/results — a lab's results read never
 * clears the clinic's flags (backend/app/results/service.py record_results_view: only a clinic person's read is a review).
 * - Header: patient, age/sex, the order REFERENCE (`short_ref`, B7), status, urgency in words + icon.
 * - Facts: the full mobile only once accepted (O-14: the API sends `phone` null before), tests with fasting /
 *   pregnancy / LMP and the clinical note, doctor and clinic — or "no doctor: phone the patient" with the app it came
 *   through and whether the patient is a child; how many new samples were asked for (limit 3, ORDER_MAX_RECOLLECTIONS).
 * - Actions by state, each from the route's own from-states (backend/app/orders/lab.py): SENT accept/decline; ACCEPTED
 *   sample collected/give back; SAMPLE_COLLECTED in testing/new sample; IN_TESTING new sample; REPORT_READY new sample
 *   and — once one was asked for — "new sample collected". Decline, give back and new sample need a reason (no default).
 *   409 ORDER_STATE_CONFLICT re-reads the order.
 * - 404: "This order is no longer at your lab…" (the patient moved it or it was cancelled) and the own-report finder.
 * - While open: the patient-free lab `/seq` every 30 s (B7, W-6) → the non-dismissable "changed" banner.
 */
import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router';
import { api, serverNow } from '../../api/client';
import { apiPath, isUuid } from '../../api/path';
import type { LabOrderOutB7, LabOrderSeq } from '../../api/b7-types';
import type { DeclineReason, RecollectionReason, ReleaseReason, Schemas } from '../../api/types';
import type { ApiError } from '../../api/errors';
import { kindOf } from '../../api/errors';
import { formatDateOnly } from '../../format/time';
import { formatPaise } from '../../format/money';
import { useSession } from '../../auth/SessionProvider';
import { LT } from '../../text/lab';
import { DECLINE_REASON_TEXT, NOT_PERFORMED_REASON_TEXT, RECOLLECTION_REASON_TEXT, RELEASE_REASON_TEXT } from '../../text/reasons';
import { ChangedBanner } from '../../ui/ChangedBanner';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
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
import { usePoll, type BackgroundRoute } from '../../ui/usePoll';
import { asApiError, useWrite } from '../../ui/useWrite';
import { LabAlertBox, OverdueMarker } from './LabAlertBox';
import { LabReportView } from './LabReportView';
import { FindReport } from './OwnReport';
import { PendingTests, ReportActions } from './ReportActions';
import { ReportForm } from './ReportForm';

const R = LT.reports;
const O = LT.order;
const MAX_RECOLLECTIONS = 3;
/** Pending tests may be marked not performed once there is a sample (service.mark_not_performed). */
const NOT_PERFORMED_STATES = new Set<Schemas['OrderStatus']>(['SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY']);
const RECOLLECT_STATES = new Set<Schemas['OrderStatus']>(['SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY']);
/** A report may be added once the sample is collected (results/service.py add_report: ORDER_STATE_CONFLICT before). */
const REPORTABLE = new Set<Schemas['OrderStatus']>(['SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY']);

export function LabResults({ order, results, ownLabId, onChanged }: {
  order: LabOrderOutB7; results: Schemas['ResultsOut']; ownLabId: string; onChanged: () => void;
}) {
  const names = Object.fromEntries(order.tests.map((t) => [t.code, t.name]));
  return (
    <section aria-labelledby="lab-results">
      <h2 id="lab-results">{R.title}</h2>
      {results.reports.length === 0 ? <p>{R.none}</p> : results.reports.map((r) => (
        <LabReportView key={r.id} report={r} ownLabId={ownLabId} orderId={order.id} testNames={names}
          actions={r.lab.id === ownLabId ? <ReportActions orderId={order.id} report={r} onChanged={onChanged} /> : null} />
      ))}
      {results.tests_not_performed.length > 0 ? (
        <>
          <h3>{R.notPerformedTitle}</h3>
          <ul>{results.tests_not_performed.map((n) => (
            <li key={n.code}>{R.notPerformedRow(names[n.code] ?? n.code, NOT_PERFORMED_REASON_TEXT[n.reason],
              formatDateOnly(n.at.slice(0, 10)))}{n.note ? <> — <span className="muted">{R.yourNote}: </span><span dir="auto">{n.note}</span></> : null}</li>
          ))}</ul>
        </>
      ) : null}
      {NOT_PERFORMED_STATES.has(order.status) ? (
        <PendingTests orderId={order.id} pending={results.tests_pending} testNames={names} onChanged={onChanged} />
      ) : null}
    </section>
  );
}

function ageSex(p: Schemas['LabPatient']): string {
  const age = p.age_years !== null ? O.age(p.age_years) : p.birth_date ? O.born(formatDateOnly(p.birth_date)) : '';
  return O.ageSex(age, O.sexes[p.sex] ?? p.sex);
}

function Header({ o }: { o: LabOrderOutB7 }) {
  return (
    <section className="patient-header" data-testid="lab-order-header" aria-label={LT.orders.cols.patient}>
      <h2><PersonName name={o.patient.full_name} /></h2>
      <span>{ageSex(o.patient)}</span>
      <OrderReference value={o.short_ref} />
      <StatusBadge status={o.status} />
      <UrgencyBadge urgency={o.urgency} />
    </section>
  );
}

function Facts({ o }: { o: LabOrderOutB7 }) {
  const F = O.facts;
  const atLimit = o.recollections >= MAX_RECOLLECTIONS;
  return (
    <>
      {o.patient_is_minor ? <p className="notice tone-info"><Icon name="info" /> {O.minor}</p> : null}
      {o.no_doctor ? (
        <p className="notice tone-warning"><Icon name="alert" /> {o.ordered_through ? O.noDoctor(o.ordered_through.name) : O.noDoctorNoApp}</p>
      ) : null}
      <dl className="facts" data-testid="lab-order-facts">
        <dt>{F.phone}</dt>
        <dd>{o.patient.phone ? <span className="mono">{o.patient.phone}</span> : (
          <><span className="mono">{o.patient.phone_mask}</span> <span className="hint">{O.phoneAfterAccept}</span></>
        )}</dd>
        {o.doctor ? <><dt>{F.doctor}</dt><dd><PersonName name={o.doctor.full_name} /> ({o.doctor.council} {o.doctor.registration_number})</dd></> : null}
        {o.clinic ? <><dt>{F.clinic}</dt><dd>{o.clinic.name}</dd></> : null}
        {o.ordered_through ? <><dt>{F.through}</dt><dd>{o.ordered_through.name}</dd></> : null}
        <dt>{F.tests}</dt>
        <dd>{o.tests.map((t, i) => <span key={t.code}>{i > 0 ? ', ' : ''}<TestName code={t.code} name={t.name} /></span>)}</dd>
        {o.fasting ? <><dt>{F.fasting}</dt><dd>{O.triState[o.fasting] ?? o.fasting}</dd></> : null}
        {o.pregnancy ? <><dt>{F.pregnancy}</dt><dd>{O.pregnancy[o.pregnancy] ?? o.pregnancy}</dd></> : null}
        {o.lmp_date ? <><dt>{F.lmp}</dt><dd>{formatDateOnly(o.lmp_date)}</dd></> : null}
        {o.clinical_note ? <><dt>{F.note}</dt><dd dir="auto">{o.clinical_note}</dd></> : null}
        {o.total_price_paise !== null ? <><dt>{F.price}</dt><dd className="mono">{formatPaise(o.total_price_paise)}</dd></> : null}
        {o.sent_at ? <><dt>{F.sent}</dt><dd><IndiaTime iso={o.sent_at} /></dd></> : null}
        {o.recollections > 0 ? (
          <>
            <dt>{F.recollections}</dt>
            <dd>{O.recollections(o.recollections, MAX_RECOLLECTIONS)}
              {o.recollection_reason ? <> — {O.recollectionLast(RECOLLECTION_REASON_TEXT[o.recollection_reason])}</> : null}
              {o.recollection_note ? <> — <span dir="auto">{o.recollection_note}</span></> : null}
            </dd>
          </>
        ) : null}
      </dl>
      {atLimit ? <p className="notice tone-warning"><Icon name="alert" /> {O.recollectionLimit}</p> : null}
    </>
  );
}

type Asking = 'decline' | 'release' | 'recollect' | null;

function Actions({ o, onChanged }: { o: LabOrderOutB7; onChanged: () => void }) {
  const [asking, setAsking] = useState<Asking>(null);
  const [reason, setReason] = useState('');
  const [note, setNote] = useState('');
  const [problem, setProblem] = useState<string | ApiError | null>(null);
  const write = useWrite();
  const atLimit = o.recollections >= MAX_RECOLLECTIONS;

  function refused(e: unknown): string | ApiError {
    const err = asApiError(e);
    if (err.code === 'ORDER_STATE_CONFLICT') { onChanged(); return O.changedSince; }
    if (err.code === 'RECOLLECTION_LIMIT_REACHED') return O.recollectionLimit;
    return err;
  }
  function step(path: 'accept' | 'sample-collected' | 'in-testing') {
    setProblem(null);
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/lab/orders/${o.id}/${path}`);
      } catch (e) { setProblem(refused(e)); return; }
      onChanged();
    });
  }
  function open(which: Asking) { setProblem(null); setReason(''); setNote(''); setAsking(which); }
  function confirm() {
    const which = asking;
    if (!which || !reason) { setProblem(O.noReason); return; }
    const route = which === 'decline' ? 'decline' : which === 'release' ? 'release' : 'recollection-needed';
    const body = { reason, ...(note.trim() ? { note: note.trim() } : {}) };
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/lab/orders/${o.id}/${route}`, { body });
      } catch (e) { setProblem(refused(e)); return; }
      setAsking(null);
      onChanged();
    });
  }

  const reasons: Array<[string, string]> = asking === 'decline'
    ? (Object.entries(DECLINE_REASON_TEXT) as Array<[DeclineReason, string]>)
    : asking === 'release' ? (Object.entries(RELEASE_REASON_TEXT) as Array<[ReleaseReason, string]>)
      : (Object.entries(RECOLLECTION_REASON_TEXT) as Array<[RecollectionReason, string]>);
  const dialog = asking === 'decline' ? { title: O.declineTitle, body: O.declineBody, confirm: O.declineConfirm }
    : asking === 'release' ? { title: O.releaseTitle, body: O.releaseBody, confirm: O.releaseConfirm }
      : { title: O.recollectTitle, body: O.recollectBody, confirm: O.recollectConfirm };
  const s = o.status;
  const buttons = (
    <div className="toolbar">
      {s === 'SENT' ? <>
        <button type="button" className="primary" disabled={write.busy} onClick={() => step('accept')}>{O.accept}</button>
        <button type="button" onClick={() => open('decline')}>{O.decline}</button>
      </> : null}
      {s === 'ACCEPTED' ? <>
        <button type="button" className="primary" disabled={write.busy} onClick={() => step('sample-collected')}>{O.sample}</button>
        <button type="button" onClick={() => open('release')}>{O.release}</button>
      </> : null}
      {s === 'SAMPLE_COLLECTED' ? (
        <button type="button" className="primary" disabled={write.busy} onClick={() => step('in-testing')}>{O.testing}</button>
      ) : null}
      {s === 'REPORT_READY' && o.recollections > 0 ? (
        <button type="button" disabled={write.busy} onClick={() => step('sample-collected')}
          aria-describedby="sample-again-hint">{O.sampleAgain}</button>
      ) : null}
      {RECOLLECT_STATES.has(s) && !atLimit ? <button type="button" onClick={() => open('recollect')}>{O.recollect}</button> : null}
    </div>
  );
  return (
    <section aria-labelledby="lab-actions">
      <h2 id="lab-actions">{O.actionsTitle}</h2>
      {buttons}
      {s === 'REPORT_READY' && o.recollections > 0 ? <p id="sample-again-hint" className="hint">{O.sampleAgainHint}</p> : null}
      {asking ? null : typeof problem === 'string'
        ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{problem}</p></div>
        : <ErrorNotice error={problem} />}
      <ConfirmDialog open={asking !== null} danger={asking !== 'recollect'} title={dialog.title} confirmLabel={dialog.confirm}
        busy={write.busy} onConfirm={confirm} onCancel={() => setAsking(null)} error={asking ? problem : null}
        confirmDisabled={!reason}>
        <p>{dialog.body}</p>
        <Field label={O.reason} required>
          {(p) => (
            <select {...p} value={reason} onChange={(e) => setReason(e.target.value)}>
              <option value="">{O.chooseReason}</option>
              {reasons.map(([code, words]) => <option key={code} value={code}>{words}</option>)}
            </select>
          )}
        </Field>
        <Field label={O.note} hint={O.noteHint}>
          {(p) => <textarea {...p} rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />}
        </Field>
      </ConfirmDialog>
    </section>
  );
}

/** The lab's `/seq` (no event_seq is on the lab's order answer, so the first poll after a read is the baseline). */
function Changed({ id, readAt, onReload }: { id: string; readAt: string; onReload: () => void }) {
  const poll = usePoll<LabOrderSeq>(apiPath`/api/v1/lab/orders/${id}/seq` as BackgroundRoute, 30_000, { enabled: true });
  const [baseline, setBaseline] = useState<number | null>(null);
  const now = poll.data?.event_seq;
  useEffect(() => { if (baseline === null && now !== undefined) setBaseline(now); }, [baseline, now]);
  const changed = (baseline !== null && now !== undefined && now !== baseline) || (poll.stopped && baseline !== null);
  if (!changed) return null;
  return <ChangedBanner since={readAt} onReload={onReload} reloadLabel={O.reloadOrder} />;
}

export default function LabOrder({ title }: { title: string }) {
  const { id = '' } = useParams<{ id: string }>();
  const valid = isUuid(id);
  const { membership } = useSession();
  const ownLabId = membership?.member_id ?? '';
  const [round, setRound] = useState(0);
  const order = useApi<LabOrderOutB7 | null>((signal) => (valid
    ? api<LabOrderOutB7>('GET', apiPath`/api/v1/lab/orders/${id}`, { signal }) : Promise.resolve(null)), [id, round],
  { isEmpty: (d) => d === null });
  const results = useApi<Schemas['ResultsOut'] | null>((signal) => (valid
    ? api<Schemas['ResultsOut']>('GET', apiPath`/api/v1/lab/orders/${id}/results`, { signal }) : Promise.resolve(null)),
  [id, round], { isEmpty: (d) => d === null });
  const [readAt, setReadAt] = useState(() => new Date(serverNow()).toISOString());
  useEffect(() => { if (order.data) setReadAt(new Date(serverNow()).toISOString()); }, [order.data]);
  const reload = () => setRound((n) => n + 1);
  const [sentVersion, setSentVersion] = useState<number | null>(null);
  const gone = order.state === 'empty' || (order.state === 'error' && order.error && kindOf(order.error) === 'not_found');
  return (
    <PageFrame title={title}>
      {gone ? (
        <>
          <div role="alert" className="notice tone-warning"><Icon name="info" /><p>{O.gone}</p></div>
          <p>{O.goneReports} <Link to="/lab/orders">{O.backToList}</Link></p>
          <FindReport />
        </>
      ) : (
        <StateView result={order}>
          {(o) => (o ? (
            <>
              {/* The poll and its baseline restart with each read of the order. */}
              <Changed key={round} id={o.id} readAt={readAt} onReload={reload} />
              <Header o={o} />
              <LabAlertBox orderId={o.id} alert={o.critical_alert} onChanged={reload} />
              <OverdueMarker overdue={o.overdue} />
              <Actions o={o} onChanged={reload} />
              <Facts o={o} />
              {sentVersion !== null ? <p role="status" className="notice tone-ok"><Icon name="check" /> {LT.report.sent(sentVersion)}</p> : null}
              {REPORTABLE.has(o.status) && o.tests_pending.length > 0 ? (
                <ReportForm key={`${round}-${o.tests_pending.join(',')}`} order={o} ageSex={ageSex(o.patient)}
                  onSent={(r) => { setSentVersion(r.version); reload(); }} onConflict={reload} />
              ) : null}
              <StateView result={results}>
                {(r) => (r ? <LabResults order={o} results={r} ownLabId={ownLabId} onChanged={reload} /> : null)}
              </StateView>
            </>
          ) : null)}
        </StateView>
      )}
    </PageFrame>
  );
}
