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
 * Web review r3: the typed report AND any open correction live here, per order (AA-5 / UX3-6: leaving the page with
 * either asks first — `useDirtyGuard`, also for the shell banner's links); after every re-read the report draft is
 * reconciled with the order (AA-3); the changed banner stays, saying "Reading the order again…", until the re-read
 * answers (UX3-8).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router';
import { api, serverNow } from '../../api/client';
import { apiPath, isUuid } from '../../api/path';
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
import { Field, useDirtyGuard } from '../../ui/Field';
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
import { asApiError, messageOf, useWrite } from '../../ui/useWrite';
import { formatOrderCode } from '../../format/codes';
import { LabAlertBox, OverdueMarker } from './LabAlertBox';
import { LabReportView } from './LabReportView';
import { FindReport } from './OwnReport';
import { correctionDirty, PendingTests, ReportActions, StaleCorrections, type CorrectionDraft, type CorrectionTarget,
  type Corrections } from './ReportActions';
import { emptyDraft, isDirty, reconcileDraft, ReportForm, UnsentDraft, type ReportDraft } from './ReportForm';

const R = LT.reports;
const O = LT.order;
const MAX_RECOLLECTIONS = 3;
/** Pending tests may be marked not performed once there is a sample (service.mark_not_performed). */
const NOT_PERFORMED_STATES = new Set<Schemas['OrderStatus']>(['SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY']);
const RECOLLECT_STATES = new Set<Schemas['OrderStatus']>(['SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY']);
/** A report may be added once the sample is collected (results/service.py add_report: ORDER_STATE_CONFLICT before). */
const REPORTABLE = new Set<Schemas['OrderStatus']>(['SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY']);

/** Z-12 (ruling D-4): the form is offered while a test waits, or is marked not performed — also on a COMPLETED order. */
function mayReport(o: Schemas['LabOrderOut']): boolean {
  const waiting = o.tests_pending.length > 0 || o.tests_not_performed.length > 0;
  return waiting && (REPORTABLE.has(o.status) || (o.status === 'COMPLETED' && o.tests_not_performed.length > 0));
}

/** "Fasting: No · Pregnant: Not known · …" — what the collector checks before the sample (UX2-10). */
function collectionFacts(o: Schemas['LabOrderOut']): string[] {
  const F = O.facts;
  const out: string[] = [];
  if (o.fasting) out.push(`${F.fasting}: ${O.triState[o.fasting] ?? o.fasting}`);
  if (o.pregnancy) out.push(`${F.pregnancy}: ${O.pregnancy[o.pregnancy] ?? o.pregnancy}`);
  if (o.lmp_date) out.push(`${F.lmp}: ${formatDateOnly(o.lmp_date)}`);
  if (o.clinical_note) out.push(`${F.note}: ${o.clinical_note}`);
  return out;
}

/** A store of corrections kept nowhere: for callers that render the results without the page (none correct). */
const NO_CORRECTIONS: Corrections = { drafts: {}, open() {}, patch() {}, close() {} };

export function LabResults({ order, results, ownLabId, onChanged, catalogue = [], hfr = false, corrections = NO_CORRECTIONS }: {
  order: Schemas['LabOrderOut']; results: Schemas['ResultsOut']; ownLabId: string; onChanged: () => void;
  catalogue?: ReadonlyArray<Schemas['CatalogueTestOut']>; hfr?: boolean; corrections?: Corrections;
}) {
  const names = Object.fromEntries(order.tests.map((t) => [t.code, t.name]));
  const target: CorrectionTarget = { patientName: order.patient.full_name, shortRef: order.short_ref, noDoctor: order.no_doctor };
  return (
    <section aria-labelledby="lab-results">
      <h2 id="lab-results">{R.title}</h2>
      <StaleCorrections reports={results.reports} corrections={corrections} ownLabId={ownLabId} />
      {results.reports.length === 0 ? <p>{R.none}</p> : results.reports.map((r) => (
        <LabReportView key={r.id} report={r} ownLabId={ownLabId} orderId={order.id} testNames={names}
          catalogue={catalogue} all={results.reports}
          actions={r.lab.id === ownLabId ? <ReportActions orderId={order.id} report={r} onChanged={onChanged}
            catalogue={catalogue} hfr={hfr} testNames={names} corrections={corrections} target={target} /> : null} />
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

function Header({ o }: { o: Schemas['LabOrderOut'] }) {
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

function Facts({ o }: { o: Schemas['LabOrderOut'] }) {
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

type Asking = 'decline' | 'release' | 'recollect' | 'sample' | null;
type Own = 'declined' | 'released';

function Actions({ o, onChanged, onGone }: { o: Schemas['LabOrderOut']; onChanged: () => void; onGone: (own: Own) => void }) {
  const [asking, setAsking] = useState<Asking>(null);
  const [reason, setReason] = useState('');
  const [note, setNote] = useState('');
  const [problem, setProblem] = useState<string | ApiError | null>(null);
  const problemRef = useRef<HTMLDivElement>(null);
  const write = useWrite();
  const atLimit = o.recollections >= MAX_RECOLLECTIONS;
  // Z-3 / UX2-5: a refusal stays on screen through the re-read it causes, and gets focus (it is what to read next).
  useEffect(() => { if (problem && !asking) problemRef.current?.focus(); }, [problem, asking]);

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
    if (which === 'sample') {
      void write.run(async () => {
        try {
          await api('POST', apiPath`/api/v1/lab/orders/${o.id}/sample-collected`);
        } catch (e) { setProblem(refused(e)); return; }
        setAsking(null);
        onChanged();
      });
      return;
    }
    if (!which || !reason) { setProblem(O.noReason); return; }
    const route = which === 'decline' ? 'decline' : which === 'release' ? 'release' : 'recollection-needed';
    const body = { reason, ...(note.trim() ? { note: note.trim() } : {}) };
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/lab/orders/${o.id}/${route}`, { body });
      } catch (e) { setProblem(refused(e)); return; }
      setAsking(null);
      if (which === 'decline') onGone('declined');
      if (which === 'release') onGone('released');
      onChanged();
    });
  }

  const reasons: Array<[string, string]> = asking === 'decline'
    ? (Object.entries(DECLINE_REASON_TEXT) as Array<[DeclineReason, string]>)
    : asking === 'release' ? (Object.entries(RELEASE_REASON_TEXT) as Array<[ReleaseReason, string]>)
      : (Object.entries(RECOLLECTION_REASON_TEXT) as Array<[RecollectionReason, string]>);
  const dialog = asking === 'decline' ? { title: O.declineTitle, body: O.declineBody, confirm: O.declineConfirm }
    : asking === 'release' ? { title: O.releaseTitle, body: O.releaseBody, confirm: O.releaseConfirm }
      : asking === 'sample' ? { title: O.sampleTitle, body: O.sampleBody, confirm: O.sampleConfirm }
        : { title: O.recollectTitle, body: O.recollectBody, confirm: O.recollectConfirm };
  const facts = collectionFacts(o);
  const s = o.status;
  const buttons = (
    <div className="toolbar">
      {s === 'SENT' ? <>
        <button type="button" className="primary" disabled={write.busy} onClick={() => step('accept')}>{O.accept}</button>
        <button type="button" onClick={() => open('decline')}>{O.decline}</button>
      </> : null}
      {s === 'ACCEPTED' ? <>
        <button type="button" className="primary" disabled={write.busy} onClick={() => open('sample')}>{O.sample}</button>
        <button type="button" onClick={() => open('release')}>{O.release}</button>
      </> : null}
      {s === 'SAMPLE_COLLECTED' ? (
        <button type="button" className="primary" disabled={write.busy} onClick={() => step('in-testing')}>{O.testing}</button>
      ) : null}
      {s === 'REPORT_READY' && o.recollections > 0 ? (
        <button type="button" disabled={write.busy} onClick={() => open('sample')}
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
      {asking || !problem ? null : (
        <div ref={problemRef} tabIndex={-1} role="alert" className="notice tone-warning">
          <Icon name="alert" /><p>{typeof problem === 'string' ? problem : messageOf(problem)}</p>
        </div>
      )}
      <ConfirmDialog open={asking !== null} danger={asking === 'decline' || asking === 'release'} title={dialog.title}
        confirmLabel={dialog.confirm} busy={write.busy} onConfirm={confirm} onCancel={() => setAsking(null)}
        error={asking ? problem : null} confirmDisabled={asking !== 'sample' && !reason}>
        <p><strong>{O.forWhom(o.patient.full_name, formatOrderCode(o.short_ref))}</strong></p>
        <p>{dialog.body}</p>
        {asking === 'sample' ? (
          <>
            <p>{O.sampleFacts}</p>
            {facts.length ? <ul>{facts.map((f) => <li key={f} dir="auto">{f}</li>)}</ul> : <p className="muted">{O.noFacts}</p>}
          </>
        ) : <>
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
        </>}
      </ConfirmDialog>
    </section>
  );
}

/** The lab's `/seq` (no event_seq is on the lab's order answer, so the first poll after a read is the baseline). */
function Changed({ id, readAt, onReload, note, busy }: { id: string; readAt: string; onReload: () => void; note: string | null;
  busy: string | null }) {
  const poll = usePoll<Schemas['LabOrderSeq']>(apiPath`/api/v1/lab/orders/${id}/seq` as BackgroundRoute, 30_000, { enabled: true });
  const [baseline, setBaseline] = useState<number | null>(null);
  const now = poll.data?.event_seq;
  useEffect(() => { if (baseline === null && now !== undefined) setBaseline(now); }, [baseline, now]);
  // A stopped poll (404: the order left this lab) is a change too — also before any baseline (API2-14).
  const changed = (baseline !== null && now !== undefined && now !== baseline) || poll.stopped;
  if (!changed) return null;
  return <ChangedBanner since={readAt} onReload={onReload} reloadLabel={O.reloadOrder} note={note} busy={busy} />;
}

export default function LabOrder({ title }: { title: string }) {
  const { id = '' } = useParams<{ id: string }>();
  const valid = isUuid(id);
  const { membership } = useSession();
  const ownLabId = membership?.member_id ?? '';
  // Z-3: re-reads keep the order and results on screen (useApi keeps the data of the SAME read). UX3-8: the change poll
  // (and its banner) restarts only when the re-read ANSWERS (keyed by the read time below), not when it is asked for.
  const order = useApi<Schemas['LabOrderOut'] | null>((signal) => (valid
    ? api<Schemas['LabOrderOut']>('GET', apiPath`/api/v1/lab/orders/${id}`, { signal }) : Promise.resolve(null)), [id],
  { isEmpty: (d) => d === null });
  const results = useApi<Schemas['ResultsOut'] | null>((signal) => (valid
    ? api<Schemas['ResultsOut']>('GET', apiPath`/api/v1/lab/orders/${id}/results`, { signal }) : Promise.resolve(null)),
  [id], { isEmpty: (d) => d === null });
  // The catalogue (a panel's components for values) and the lab's own HFR id (Z-7) — read once per page.
  const catalogue = useApi<Schemas['CataloguePage']>((signal) => api('GET', '/api/v1/catalogue/tests', { signal }), [],
    { isEmpty: () => false });
  const profile = useApi<Schemas['MemberProfileOut']>((signal) => api('GET', '/api/v1/members/me', { signal }), [],
    { isEmpty: () => false });
  const [readAt, setReadAt] = useState(() => new Date(serverNow()).toISOString());
  useEffect(() => { if (order.data) setReadAt(new Date(serverNow()).toISOString()); }, [order.data]);
  const { reload: reloadOrder } = order;
  const { reload: reloadResults } = results;
  const reload = useCallback(() => { reloadOrder(); reloadResults(); }, [reloadOrder, reloadResults]);
  const [sentVersion, setSentVersion] = useState<number | null>(null);
  // Z-3: the typed report lives HERE, per order id, above every re-read; cleared only after a successful send.
  const [drafts, setDrafts] = useState<Record<string, ReportDraft>>({});
  const draft = drafts[id] ?? emptyDraft();
  const onDraft = useCallback((patch: Partial<ReportDraft> | ((d: ReportDraft) => Partial<ReportDraft>)) => {
    setDrafts((all) => {
      const was = all[id] ?? emptyDraft();
      return { ...all, [id]: { ...was, ...(typeof patch === 'function' ? patch(was) : patch) } };
    });
  }, [id]);
  // AA-3: after every re-read, a ticked test the order no longer lets this report cover leaves the draft (named).
  const known = useMemo(() => new Map((catalogue.data?.items ?? []).map((t) => [t.code, t])), [catalogue.data]);
  useEffect(() => {
    if (!order.data) return;
    const o = order.data;
    onDraft((d) => reconcileDraft(d, o, known) ?? {});
  }, [order.data, known, onDraft]);
  // AA-5 / UX3-12: open corrections, per order and report — kept through every re-read; leaving asks first.
  const [allCorrections, setAllCorrections] = useState<Record<string, Record<string, CorrectionDraft>>>({});
  const corrections: Corrections = useMemo(() => ({
    drafts: allCorrections[id] ?? {},
    open: (rid, d) => setAllCorrections((all) => ({ ...all, [id]: { ...(all[id] ?? {}), [rid]: d } })),
    patch: (rid, patch) => setAllCorrections((all) => {
      const mine = all[id] ?? {};
      const was = mine[rid];
      return was ? { ...all, [id]: { ...mine, [rid]: { ...was, ...patch } } } : all;
    }),
    close: (rid) => setAllCorrections((all) => {
      const { [rid]: _gone, ...rest } = all[id] ?? {};
      return { ...all, [id]: rest };
    }),
  }), [allCorrections, id]);
  const dirty = isDirty(draft) || Object.values(corrections.drafts).some(correctionDirty);
  const leaving = useDirtyGuard(dirty);
  const [own, setOwn] = useState<{ id: string; what: Own } | null>(null);
  const gone = order.state === 'empty' || (order.state === 'error' && order.error && kindOf(order.error) === 'not_found');
  const goneWords = own?.id === id ? (own.what === 'declined' ? O.goneDeclined : O.goneReleased) : O.gone;
  return (
    <PageFrame title={title}>
      {leaving}
      {gone ? (
        <>
          <div role="alert" className="notice tone-warning"><Icon name="info" /><p>{goneWords}</p></div>
          <p>{O.goneReports} <Link to="/lab/orders">{O.backToList}</Link></p>
          <FindReport />
        </>
      ) : (
        <StateView result={order}>
          {(o) => (o ? (
            <>
              {/* The poll and its baseline restart with each ANSWERED read of the order (UX3-8). */}
              <Changed key={readAt} id={o.id} readAt={readAt} onReload={reload}
                note={isDirty(draft) ? O.draftKept : null} busy={order.refreshing ? O.rereading : null} />
              <Header o={o} />
              <LabAlertBox orderId={o.id} alert={o.critical_alert} onChanged={reload} clinicName={o.clinic?.name ?? null}
                clinicPhone={o.clinic_phone ?? null} patientPhone={o.patient.phone}
                forWhom={LT.alert.contactedFor(o.patient.full_name, formatOrderCode(o.short_ref))} />
              <OverdueMarker overdue={o.overdue} />
              {/* UX2-10: the facts the collector must read come BEFORE the actions. */}
              <Facts o={o} />
              <Actions o={o} onChanged={reload} onGone={(what) => setOwn({ id: o.id, what })} />
              {sentVersion !== null ? <p role="status" className="notice tone-ok"><Icon name="check" /> {LT.report.sent(sentVersion)}</p> : null}
              {mayReport(o) ? (
                <ReportForm order={o} ageSex={ageSex(o.patient)} catalogue={catalogue.data?.items ?? []}
                  hfr={Boolean(profile.data?.hfr_id)} draft={draft} onDraft={onDraft}
                  results={results.data ?? null} ownLabId={ownLabId}
                  onSent={(r) => { setSentVersion(r.version); setDrafts((all) => ({ ...all, [o.id]: emptyDraft() })); reload(); }}
                  onConflict={reload} />
              ) : isDirty(draft) ? (
                // AA-3: the form can no longer be offered but something was typed — never dropped silently.
                <UnsentDraft draft={draft} names={Object.fromEntries(o.tests.map((t) => [t.code, t.name]))}
                  results={results.data ?? null} ownLabId={ownLabId}
                  onDiscard={() => setDrafts((all) => ({ ...all, [o.id]: emptyDraft() }))} />
              ) : null}
              <StateView result={results}>
                {(r) => (r ? <LabResults order={o} results={r} ownLabId={ownLabId} onChanged={reload}
                  catalogue={catalogue.data?.items ?? []} hfr={Boolean(profile.data?.hfr_id)} corrections={corrections} /> : null)}
              </StateView>
            </>
          ) : null)}
        </StateView>
      )}
    </PageFrame>
  );
}
