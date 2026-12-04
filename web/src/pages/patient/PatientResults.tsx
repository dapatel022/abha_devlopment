/**
 * The patient's results (plan WEB A21; GET /api/v1/patient/order/results — backend/app/results/router_patient.py).
 * The API sends CURRENT reports only (never a superseded or withdrawn one) and no lab free text; this page renders each
 * value with `PatientResultValue` only (no comment, interpretation, conclusion or interpreter can reach the patient),
 * the API's own sentences as sent (`critical_notice`, `correction.text`), and the tests still pending or not done by
 * name. Every name comes from the answer itself (plan WEB B9, API-4): each value's `test_name` and the `test_names` map
 * (a panel component such as HB under CBC is not one of the order's tests); the header says whose results these are
 * (B9, UX-7: the API's short name, birth year or age band, and the order reference) — a family sharing one phone. Once results are on screen, the visit ends after VITE_PATIENT_IDLE_MINUTES idle minutes (OD-W9, shared phones).
 */
import { useState } from 'react';
import { api, serverNow } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatIST, TIME_NOT_KNOWN } from '../../format/time';
import { patientIdleMinutes, usePatientIdle } from '../../patient/patientIdle';
import { usePatient } from '../../patient/PatientProvider';
import { PT } from '../../text/patient';
import { Icon } from '../../ui/Icon';
import { PatientHeader } from '../../ui/PatientHeader';
import { PatientResultValue, type ValueMark } from '../../ui/PatientResultValue';
import { valueText } from '../../ui/range';
import { PatientIdleWarning } from './PatientIdleWarning';
import { PdfLink } from '../../ui/PdfLink';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { PatientAbha } from './PatientAbha';
import { ResultLinkNeeded } from './ResultLinkNeeded';

type Order = Schemas['PatientOrderOut'];
type Results = Schemas['PatientResultsOut'];
/** The order states a RESULT link opens (backend/app/orders/patients.py:RESULT_STATES). */
const RESULT_STATES: ReadonlyArray<Order['status']> = ['REPORT_READY', 'COMPLETED', 'IN_TESTING', 'CLOSED_NOT_PERFORMED'];

const PDF_TEXT = { get: PT.getPdf, open: PT.openPdf, minutes: PT.pdfMinutes, expired: PT.pdfExpired, bad: PT.pdfBadLink };

/**
 * The mark of ONE value from the report's `corrected_later` (web review r1 Y-6, r2 Z-2). A mark names the ORDERED test
 * (`CBC`); a value carries its own code (`CBC`, or a panel part such as `HB`). The patient cannot read the catalogue, so a
 * part takes its panel's mark only when the report covers exactly that ONE test (then every value on it belongs to it);
 * otherwise a part is never marked — a value of another test must never be told "ignore this value". The report-level
 * line beside the PDF (`PdfMarks`) names every mark in any case.
 */
function markFor(v: Schemas['PatientValueOut'], report: Schemas['PatientReportOut'],
  all: ReadonlyArray<Schemas['PatientReportOut']>): ValueMark | undefined {
  const part = !report.tests.includes(v.test_code);
  const m = report.corrected_later.find((c) => c.test === v.test_code
    || (part && report.tests.length === 1 && report.tests[0] === c.test));
  if (!m) return undefined;
  if (m.change === 'WITHDRAWN') return { kind: 'withdrawn' };
  const newer = all.find((r) => r.id === m.correction_report_id)?.values.find((n) => n.test_code === v.test_code);
  return { kind: 'corrected', newer: newer ? valueText(newer) : null };
}

/** The India date of an API time ("3 Dec 2026"), or null when there is none. */
function indiaDate(iso: string | null): string | null {
  if (!iso) return null;
  const at = formatIST(iso);
  return at === TIME_NOT_KNOWN ? null : (at.split(',')[0] ?? null);
}

/** Beside "Get the report PDF": every value this PDF still prints that was later withdrawn or corrected (Z-2). */
function PdfMarks({ report, all, name }: {
  report: Schemas['PatientReportOut']; all: ReadonlyArray<Schemas['PatientReportOut']>; name: (code: string) => string;
}) {
  if (report.corrected_later.length === 0) return null;
  return (
    <>
      {report.corrected_later.map((m) => (
        <p key={`${m.test}-${m.change}`} className="notice tone-warning" data-testid={`pdf-mark-${report.id}-${m.test}`}>
          <Icon name="alert" />{' '}
          {PT.pdfAlsoPrints(name(m.test), m.change, indiaDate(m.corrected_on),
            all.find((r) => r.id === m.correction_report_id)?.version ?? null)}
        </p>
      ))}
    </>
  );
}

function Report({ report, all, names, noDoctor }: {
  report: Schemas['PatientReportOut']; all: ReadonlyArray<Schemas['PatientReportOut']>; names: ReadonlyMap<string, string>;
  noDoctor: boolean;
}) {
  const name = (code: string) => names.get(code) ?? code;
  return (
    <article className="report" aria-labelledby={`r-${report.id}`}>
      <h3 id={`r-${report.id}`}>{report.tests.map(name).join(', ')}</h3>
      <p className="muted">{PT.reportVersion(report.version)} · {formatIST(report.created_at)}</p>
      {report.correction ? (
        <p className="notice tone-info"><Icon name="info" />{' '}{report.correction.text}</p>
      ) : null}
      <div className="values">
        {report.values.map((v, i) => (
          <PatientResultValue key={`${v.test_code}-${i}`} value={v} name={v.test_name} mark={markFor(v, report, all)}
            testId={`value-${report.id}-${v.test_code}`} noDoctor={noDoctor} />
        ))}
      </div>
      <div data-testid="pdf-box">
        <PdfMarks report={report} all={all} name={name} />
        <PdfLink text={PDF_TEXT} request={() => api<Schemas['DownloadLink']>('POST',
          apiPath`/api/v1/patient/order/results/${report.id}/download-link`, { auth: 'patient' })} />
      </div>
    </article>
  );
}

function ResultsView({ data, order }: { data: Results; order: Order }) {
  const { endVisit } = usePatient();
  const minutes = patientIdleMinutes();
  const idle = usePatientIdle(true, minutes, endVisit);
  // Server time (web review r2, Z-10): a phone's clock may be wrong by half an hour.
  const [asOf] = useState(() => new Date(serverNow()).toISOString());
  // The answer's own names first (B9); the order's names only for a code the answer did not name.
  const names = new Map([...order.tests.map((t) => [t.code, t.name] as const), ...Object.entries(data.test_names)]);
  const name = (code: string) => names.get(code) ?? code;
  const who = data.patient;
  return (
    <section aria-labelledby="results-title">
      <PatientHeader label={PT.resultsForLabel} lead={PT.resultsFor} name={who.name} shortRef={who.short_ref}
        ageSex={who.birth_year !== null ? PT.bornIn(who.birth_year) : who.age_band !== null ? PT.ageBand(who.age_band) : ''} />
      <h2 id="results-title">{PT.resultsTitle}</h2>
      {order.consent_basis_text ? (
        <p className="muted" dir="auto" data-testid="consent-basis-results">{order.consent_basis_text}</p>
      ) : null}
      <p className="muted">{PT.resultsAsOf} {formatIST(asOf)} · {PT.resultsVisitEnds(minutes)}</p>
      {data.critical_notice ? (
        <div role="alert" className="notice tone-critical"><Icon name="critical" /><p>{data.critical_notice}</p></div>
      ) : null}
      {data.status === 'CLOSED_NOT_PERFORMED' ? <p className="notice tone-warning">{PT.closedNotPerformed}</p> : null}
      {data.reports.length === 0 ? <p>{PT.noResultsYet}</p> : null}
      {data.reports.map((r) => <Report key={r.id} report={r} all={data.reports} names={names}
        noDoctor={order.doctor_name === null} />)}
      {data.tests_pending.length > 0 ? (
        <p><strong>{PT.waitingFor}:</strong> {data.tests_pending.map(name).join(', ')}</p>
      ) : null}
      {data.tests_not_performed.length > 0 ? (
        <p><strong>{PT.notPerformed}:</strong> {data.tests_not_performed.map(name).join(', ')}</p>
      ) : null}
      {data.reports.length > 0 ? <PatientAbha /> : null}
      {idle.warning ? <PatientIdleWarning secondsLeft={idle.secondsLeft} onStay={idle.stay} /> : null}
    </section>
  );
}

export function PatientResults({ order }: { order: Order }) {
  const wanted = RESULT_STATES.includes(order.status);
  const read = useApi<Results | null>((signal) => (wanted
    ? api<Results>('GET', '/api/v1/patient/order/results', { auth: 'patient', signal }) : Promise.resolve(null)),
  [wanted, order.status], { isEmpty: () => false });
  if (!wanted) return null;
  if (read.state === 'error' && read.error?.code === 'RESULT_LINK_REQUIRED') {
    // A choice link: say where results open only when there ARE results (an order in testing has none to show).
    return order.results_available ? <ResultLinkNeeded shortRef={order.short_ref} askAbout={order.ask_about_text} /> : null;
  }
  return <StateView result={read}>{(data) => (data ? <ResultsView data={data} order={order} /> : null)}</StateView>;
}
