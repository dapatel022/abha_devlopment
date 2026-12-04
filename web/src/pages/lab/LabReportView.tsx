/**
 * One report as the LAB sees it (plan WEB A17; backend/app/results/schemas.py ReportOut). Its own reports whole —
 * values exactly as sent, comment, correction and withdrawal notes, repeated tests and later corrections, the PDF on a
 * press. A report WITHDRAWN by another lab reaches this lab as a marker only (no file id, no values — ruling E-2): the
 * marker is all that is shown, with no download.
 */
import type { ReactNode } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatDateOnly } from '../../format/time';
import { LT } from '../../text/lab';
import { CORRECTION_REASON_TEXT, WITHDRAWAL_REASON_TEXT } from '../../text/reasons';
import { Icon } from '../../ui/Icon';
import { IndiaTime } from '../../ui/IndiaTime';
import { PdfLink } from '../../ui/PdfLink';
import { ResultValue } from '../../ui/ResultValue';
import { TestName } from '../../ui/TestName';

const R = LT.reports;
type Report = Schemas['ReportOut'];

function names(codes: string[], known: Record<string, string>): ReactNode {
  return codes.map((c, i) => <span key={c}>{i > 0 ? ', ' : ''}<TestName code={c} {...(known[c] ? { name: known[c] } : {})} /></span>);
}

function dateOf(iso: string | null | undefined): string {
  return iso ? formatDateOnly(iso.slice(0, 10)) : '';
}

/** True when this lab may see the report whole: its own report, or one not withdrawn. */
export function isMarkerOnly(report: Report, ownLabId: string): boolean {
  return report.status === 'WITHDRAWN' && (report.file_id === null || report.lab.id !== ownLabId);
}

/** Z-2: each value this report's PDF still prints that was withdrawn or corrected later — by NAME, beside the PDF. */
export function PdfMarks({ report, all, nameOf }: { report: Report; all?: ReadonlyArray<Report>; nameOf: (code: string) => string }) {
  if (report.corrected_later.length === 0) return null;
  return (
    <div data-testid="pdf-marks">
      {report.corrected_later.map((m) => (
        <p key={`${m.test}-${m.change}`} className="notice tone-warning"><Icon name="alert" />{' '}
          {m.change === 'WITHDRAWN' ? R.pdfWithdrawn(nameOf(m.test), dateOf(m.corrected_on))
            : R.pdfCorrected(nameOf(m.test), dateOf(m.corrected_on),
              all?.find((r) => r.id === m.correction_report_id)?.version ?? null)}
        </p>
      ))}
    </div>
  );
}

export function LabReportView({ report, ownLabId, orderId, testNames, actions, catalogue = [], all }: {
  report: Report; ownLabId: string; orderId: string | null; testNames: Record<string, string>; actions?: ReactNode;
  /** The catalogue's names for a code the order does not name (a panel's part). */
  catalogue?: ReadonlyArray<Schemas['CatalogueTestOut']>;
  /** Every report of the order (to name the version a correction is in). */
  all?: ReadonlyArray<Report>;
}) {
  const nameOf = (code: string) => testNames[code] ?? catalogue.find((t) => t.code === code)?.name ?? code;
  const title = `${R.version(report.version)} — ${R.statuses[report.status] ?? report.status}`;
  if (isMarkerOnly(report, ownLabId)) {
    return (
      <article className="report" aria-label={title} data-testid={`report-${report.version}`}>
        <h3><Icon name="cross" /> {title}</h3>
        <p>{R.tests}: {names(report.tests, testNames)}</p>
        <p>{R.withdrawnOn(dateOf(report.withdrawn_at), report.withdrawal_reason
          ? WITHDRAWAL_REASON_TEXT[report.withdrawal_reason] : '')}</p>
        <p className="muted">{R.otherLab}</p>
      </article>
    );
  }
  const own = report.lab.id === ownLabId;
  const request = () => (own
    ? api<Schemas['DownloadLink']>('POST', apiPath`/api/v1/lab/reports/${report.id}/download-link`)
    : api<Schemas['DownloadLink']>('POST', apiPath`/api/v1/lab/orders/${orderId ?? ''}/results/${report.id}/download-link`));
  return (
    <article className={`report${report.status === 'CURRENT' ? '' : ' value-superseded'}`} aria-label={title}
      data-testid={`report-${report.version}`}>
      <h3>{report.status === 'WITHDRAWN' ? <Icon name="cross" /> : null}{title}</h3>
      <dl className="facts">
        <dt>{R.reportId}</dt><dd className="mono">{report.id}</dd>
        <dt>{R.tests}</dt><dd>{names(report.tests, testNames)}</dd>
        <dt>{R.created}</dt><dd><IndiaTime iso={report.created_at} /></dd>
        {report.kind === 'CORRECTION' && report.correction_reason ? (
          <><dt>{R.kinds.CORRECTION}</dt><dd>{R.correctedBecause(CORRECTION_REASON_TEXT[report.correction_reason])}</dd></>
        ) : null}
        {report.correction_note ? <><dt>{R.correctionNote}</dt><dd dir="auto">{report.correction_note}</dd></> : null}
        {report.superseded_at ? <><dt>{R.supersededOn}</dt><dd><IndiaTime iso={report.superseded_at} /></dd></> : null}
      </dl>
      {report.status === 'WITHDRAWN' ? (
        <p className="notice tone-warning"><Icon name="alert" /> {R.withdrawnOn(dateOf(report.withdrawn_at),
          report.withdrawal_reason ? WITHDRAWAL_REASON_TEXT[report.withdrawal_reason] : '')}</p>
      ) : null}
      {report.withdrawal_note ? <p><span className="muted">{R.withdrawalNote}: </span><span dir="auto">{report.withdrawal_note}</span></p> : null}
      {report.critical_ticked ? <p className="notice tone-critical"><Icon name="critical" /> {R.criticalTicked}</p> : null}
      {report.repeated_tests.length > 0 ? <p>{R.repeated(report.repeated_tests.join(', '))}</p> : null}
      <h4>{R.values}</h4>
      {report.values.length === 0 ? <p className="muted">{R.noValues}</p> : (
        <div className="values">{report.values.map((v, i) => <ResultValue key={`${v.test_code}-${v.analyte ?? ''}-${i}`} value={v} />)}</div>
      )}
      {report.comment ? <p><span className="muted">{R.yourComment}: </span><span dir="auto">{report.comment}</span></p> : null}
      <PdfMarks report={report} {...(all ? { all } : {})} nameOf={nameOf} />
      {report.file_id ? <PdfLink request={request} text={R.pdf} /> : null}
      {actions}
    </article>
  );
}
