/**
 * The order's results for a clinic person (plan WEB A13). Read ONLY on a person's press — "Show results — this records
 * that you reviewed them", "Show the critical result (records your review)" or the changed banner's "Reload results" —
 * because a clinic person's results read is their REVIEW (backend/app/results/service.py record_results_view →
 * mark_reviewed, ruling E-7): it clears the clinic's flags for everyone. Never on open, focus, a timer or a poll (W-1).
 * The read state lives in the order page (`useResultsOnPress`) so the critical panel and this panel share one read.
 *
 * Shown (W-7, coverage #30/#37/#41): the fixed patient header; "Results as of HH:MM IST"; CURRENT versions first; each
 * SUPERSEDED version collapsed under "Replaced on <date> by version N — do not use", its values struck through and
 * marked "replaced"; a WITHDRAWN version as a marker only (version, date, reason code in words — never its note, values
 * or file: ruling E-2); correction notices, repeated tests, values corrected later and tests not performed — all from
 * the REPORT DATA, so they survive the flags being cleared. PDFs through PdfLink (5-minute link, new tab).
 */
import { useEffect, useRef, useState } from 'react';
import { api, serverNow } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatClockIST, formatDateOnly } from '../../format/time';
import { CO } from '../../text/clinicOrder';
import { CORRECTION_REASON_TEXT, NOT_PERFORMED_REASON_TEXT, WITHDRAWAL_REASON_TEXT } from '../../text/reasons';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Icon } from '../../ui/Icon';
import { PatientHeader } from '../../ui/PatientHeader';
import { PdfLink } from '../../ui/PdfLink';
import { ResultValue } from '../../ui/ResultValue';
import { TestName } from '../../ui/TestName';
import { useWrite } from '../../ui/useWrite';
import type { ApiError } from '../../api/errors';

const R = CO.results;
type Report = Schemas['ReportOut'];

export interface ResultsRead {
  shown: { data: Schemas['ResultsOut']; at: string } | null;
  /** Web review r3 (AA-1): results were read on this page, but the order now says its results changed since. */
  updated: boolean;
  busy: boolean;
  error: ApiError | null;
  /** The person's press: reads the results (their review). */
  read(): void;
}

/** Statuses in which the API sends the order's results summary (orders/service.py _results_summary). */
const SUMMARY_STATES = new Set<Schemas['OrderStatus']>(['REPORT_READY', 'COMPLETED']);

function marker(status: Schemas['OrderStatus'], count: number, current: string[], pending: string[]): string {
  const sent = SUMMARY_STATES.has(status) || (status === 'IN_TESTING' && count > 0);
  return sent ? `${count}|${current.join(',')}|${pending.join(',')}` : 'none';
}

/**
 * Web review r3 (AA-1): the results' version marker as the ORDER states it (its `results` summary: every report row
 * counted, the current ones by id, the tests pending) — and the same marker computed from a results read, so the two
 * compare (backend/app/results/service.py results_summary builds the summary from the very rows the read returns).
 */
export function orderResultsMarker(o: Pick<Schemas['OrderOut'], 'status' | 'results'>): string {
  const s = o.results;
  return s ? marker(o.status, s.report_count, s.current_report_ids, s.tests_pending) : 'none';
}

export function readResultsMarker(r: Schemas['ResultsOut']): string {
  const byVersion = [...r.reports].sort((a, b) => a.version - b.version);
  return marker(r.status, byVersion.length, byVersion.filter((x) => x.status === 'CURRENT').map((x) => x.id), r.tests_pending);
}

/**
 * The results a person asked to see. Held by the PAGE (above the order's re-reads), so re-reading the order after an
 * action — acknowledging a critical result, cancelling, resending — keeps the results on screen instead of asking for a
 * second review (plan WEB D1, found by the first live run). Kept per order id: another order's page never shows them.
 * Web review r3 (AA-1, UX3-1): kept ONLY while the order's results have not changed — the hold also carries the
 * results' marker (as the order stated it when they were read, and as the read itself gives it); an order read whose
 * marker is neither drops them (`updated`). Never read again by itself: a clinic person's read is their REVIEW (W-1).
 */
export function useResultsOnPress(orderId: string, orderMarker: string): ResultsRead {
  const [held, setHeld] = useState<{ orderId: string; shown: NonNullable<ResultsRead['shown']>; markers: string[] } | null>(null);
  const write = useWrite();
  const mine = held && held.orderId === orderId ? held : null;
  const current = mine !== null && mine.markers.includes(orderMarker);
  return {
    shown: mine && current ? mine.shown : null, updated: mine !== null && !current, busy: write.busy, error: write.error,
    read() {
      const atRead = orderMarker;
      void write.run(async () => {
        const data = await api<Schemas['ResultsOut']>('GET', apiPath`/api/v1/orders/${orderId}/results`);
        setHeld({ orderId, shown: { data, at: new Date(serverNow()).toISOString() }, markers: [atRead, readResultsMarker(data)] });
      });
    },
  };
}

export function dateOf(iso: string | null | undefined): string {
  return iso ? formatDateOnly(iso.slice(0, 10)) : '';
}

/** CURRENT first (in the server's order), then the rest in the server's order. */
export function currentFirst(reports: Report[]): Report[] {
  return [...reports.filter((r) => r.status === 'CURRENT'), ...reports.filter((r) => r.status !== 'CURRENT')];
}

function Repeated({ r }: { r: Report }) {
  return r.repeated_tests.length > 0 ? <p className="value-mark">{R.repeated(r.repeated_tests.join(', '))}</p> : null;
}

/** Z-2: each value this report's PDF still prints that was withdrawn or corrected later — by NAME, beside the PDF. */
function PdfMarks({ r, all, names }: { r: Report; all: Report[]; names: Record<string, string> }) {
  if (r.corrected_later.length === 0) return null;
  return (
    <div data-testid="pdf-marks">
      {r.corrected_later.map((m) => (
        <p key={`${m.test}-${m.change}`} className="notice tone-warning"><Icon name="alert" />{' '}
          {m.change === 'WITHDRAWN' ? R.pdfWithdrawn(names[m.test] ?? m.test, dateOf(m.corrected_on))
            : R.pdfCorrected(names[m.test] ?? m.test, dateOf(m.corrected_on),
              all.find((x) => x.id === m.correction_report_id)?.version ?? null)}
        </p>
      ))}
    </div>
  );
}

function Pdf({ orderId, report }: { orderId: string; report: Report }) {
  if (!report.file_id) return null;
  return <PdfLink request={() => api<Schemas['DownloadLink']>('POST',
    apiPath`/api/v1/orders/${orderId}/results/${report.id}/download-link`)} text={R.pdf} />;
}

function Body({ orderId, r, all, names }: { orderId: string; r: Report; all: Report[]; names: Record<string, string> }) {
  return (
    <>
      <p className="muted">{R.lab}: {r.lab.name} · {R.sent} {dateOf(r.created_at)} · {r.tests.map((t, i) => (
        <span key={t}>{i > 0 ? ', ' : ''}<TestName code={t} {...(names[t] ? { name: names[t] } : {})} /></span>))}</p>
      {r.kind === 'CORRECTION' && r.correction_reason ? (
        <div className="notice tone-warning">
          <Icon name="alert" />
          <div>
            <p><strong>{R.correctionNotice(dateOf(r.created_at), CORRECTION_REASON_TEXT[r.correction_reason])}</strong></p>
            {r.correction_note ? <p><span className="muted">{R.correctionNote}: </span><span dir="auto">{r.correction_note}</span></p> : null}
          </div>
        </div>
      ) : null}
      <Repeated r={r} />
      <div className="values">{r.values.map((v, i) => <ResultValue key={`${v.test_code}-${v.analyte ?? ''}-${i}`} value={v} />)}</div>
      {r.comment ? <p><span className="muted">{R.labComment}: </span><span dir="auto">{r.comment}</span></p> : null}
      {r.interpreter ? <p><span className="muted">{R.interpreter}: </span><span dir="auto">{r.interpreter.name}</span> ({r.interpreter.registration_number})</p> : null}
      {r.conclusion ? <p><span className="muted">{R.conclusion}: </span><span dir="auto">{r.conclusion}</span></p> : null}
      <PdfMarks r={r} all={all} names={names} />
      <Pdf orderId={orderId} report={r} />
    </>
  );
}

function Version({ orderId, r, all, names }: { orderId: string; r: Report; all: Report[]; names: Record<string, string> }) {
  if (r.status === 'WITHDRAWN') {
    return (
      <article className="report" data-testid={`version-${r.version}`}>
        <p><Icon name="cross" /> {R.withdrawnMarker(r.version, dateOf(r.withdrawn_at),
          r.withdrawal_reason ? WITHDRAWAL_REASON_TEXT[r.withdrawal_reason] : '')}</p>
        <p className="muted">{R.withdrawnTests}: {r.tests.map((t) => names[t] ?? t).join(', ')}</p>
      </article>
    );
  }
  if (r.status === 'SUPERSEDED') {
    const next = all.find((x) => x.id === r.superseded_by_report_id);
    return (
      <details className="report" data-testid={`version-${r.version}`}>
        <summary>{next ? R.superseded(dateOf(r.superseded_at), next.version) : R.supersededNoNext(dateOf(r.superseded_at))}</summary>
        <div className="value-superseded">
          <p className="value-mark"><Icon name="cross" /> {R.replacedMark}</p>
          <Body orderId={orderId} r={r} all={all} names={names} />
        </div>
      </details>
    );
  }
  return (
    <article className="report" data-testid={`version-${r.version}`}>
      <h3>{R.current(r.version)}</h3>
      <Body orderId={orderId} r={r} all={all} names={names} />
    </article>
  );
}

export function ResultsPanel({ order, results, ageSex }: { order: Schemas['OrderOut']; results: ResultsRead; ageSex: string }) {
  const names = Object.fromEntries(order.tests.map((t) => [t.code, t.name]));
  const shown = results.shown;
  const updatedRef = useRef<HTMLDivElement>(null);
  // AA-1: when the order says its results changed, the old ones go and the page says so — focus moves there.
  useEffect(() => { if (results.updated) updatedRef.current?.focus(); }, [results.updated]);
  return (
    <section aria-labelledby="results-title">
      <h2 id="results-title">{R.title}</h2>
      {!shown ? (
        <>
          {results.updated ? (
            <div ref={updatedRef} tabIndex={-1} role="alert" className="notice tone-warning">
              <Icon name="alert" /><p>{R.updated}</p>
            </div>
          ) : null}
          <p className="hint">{R.showHint}</p>
          <button type="button" className="primary" disabled={results.busy} onClick={results.read}>{R.show}</button>
        </>
      ) : (
        <div data-testid="results">
          <PatientHeader name={order.patient.full_name} ageSex={ageSex} shortRef={order.short_ref} />
          <p className="muted">{R.asOf(formatClockIST(shown.at))}</p>
          {shown.data.status === 'CLOSED_NOT_PERFORMED' ? <p className="notice tone-warning"><Icon name="alert" /> {R.closedNotPerformed}</p> : null}
          {shown.data.tests_pending.length > 0 ? (
            <p>{R.pending}: {shown.data.tests_pending.map((t) => names[t] ?? t).join(', ')}</p>
          ) : null}
          {shown.data.reports.length === 0 ? <p>{R.none}</p>
            : currentFirst(shown.data.reports).map((r) => (
              <Version key={r.id} orderId={order.id} r={r} all={shown.data.reports} names={names} />
            ))}
          {shown.data.tests_not_performed.length > 0 ? (
            <>
              <h3>{R.notPerformedTitle}</h3>
              <ul>{shown.data.tests_not_performed.map((n) => (
                <li key={n.code}>{R.notPerformed(names[n.code] ?? n.code, NOT_PERFORMED_REASON_TEXT[n.reason], dateOf(n.at))}
                  {n.note ? <> — <span dir="auto">{n.note}</span></> : null}</li>
              ))}</ul>
            </>
          ) : null}
        </div>
      )}
      <ErrorNotice error={results.error} />
    </section>
  );
}
