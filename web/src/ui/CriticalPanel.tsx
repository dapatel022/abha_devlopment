/**
 * A critical result on the clinic's order page (plan WEB A13, W-7, W-13; design §4.2a). A non-dismissable
 * `role="alert"` panel (assertive) — never a toast, no close. At once: when it was raised and when the clinic's admins
 * are (or were) texted, in IST. "Show the critical result (records your review)" reads the results (the person's review,
 * E-7) and then shows each CRITICAL value — test name, value, unit, range, flag in words — from the report the alert
 * was raised on, or, when that report has since been replaced, from the version that replaced it (said in words).
 * Only AFTER the values are on screen, and only when `viewer_actions.may_acknowledge` (B7 — the same rule the
 * acknowledge route uses), is "acknowledge" offered, asked first; others are told who can. An acknowledged alert is a
 * plain line naming who and when; an alert closed by a withdrawal says so.
 */
import { useState } from 'react';
import { api } from '../api/client';
import { apiPath } from '../api/path';
import type { Schemas } from '../api/types';
import { formatDateOnly } from '../format/time';
import { CO } from '../text/clinicOrder';
import { CORRECTION_REASON_TEXT } from '../text/reasons';
import { ConfirmDialog } from './ConfirmDialog';
import { ErrorNotice } from './ErrorNotice';
import { Icon } from './Icon';
import { IndiaTime } from './IndiaTime';
import { PdfLink } from './PdfLink';
import { ResultValue } from './ResultValue';
import { useWrite } from './useWrite';

const C = CO.critical;
type Report = Schemas['ReportOut'];
const CRITICAL_FLAGS = new Set(['CRITICAL', 'CRITICAL_LOW', 'CRITICAL_HIGH']);

/** The report the alert was raised on, and the version in force now (following each replacement). */
export function alertReports(reports: Report[], reportId: string): { raised?: Report; now?: Report } {
  const raised = reports.find((r) => r.id === reportId);
  let now = raised;
  const seen = new Set<string>();
  while (now && now.status === 'SUPERSEDED' && now.superseded_by_report_id && !seen.has(now.id)) {
    seen.add(now.id);
    const next = reports.find((r) => r.id === now?.superseded_by_report_id);
    if (!next) break;
    now = next;
  }
  return { raised, now };
}

function dateOf(iso: string | null | undefined): string {
  return iso ? formatDateOnly(iso.slice(0, 10)) : '';
}

function criticalOf(r: Report | undefined): Schemas['ValueOut'][] {
  return r ? r.values.filter((v) => v.flag && CRITICAL_FLAGS.has(v.flag)) : [];
}

function Pdf({ orderId, report }: { orderId: string; report: Report }) {
  if (!report.file_id) return null;
  return <PdfLink request={() => api<Schemas['DownloadLink']>('POST',
    apiPath`/api/v1/orders/${orderId}/results/${report.id}/download-link`)} text={CO.results.pdf} />;
}

/**
 * Web review r3 (AA-1, UX3-1, UX3-7): what the panel shows of the alert's report, and whether that is enough to offer
 * "acknowledge". Never enough without the alert's report in the read (or with a version that is no longer current).
 */
function AlertReport({ orderId, raised, now }: { orderId: string; raised: Report; now: Report }) {
  const replaced = raised.id !== now.id;
  const nowCritical = criticalOf(now);
  const key = (v: Schemas['ValueOut'], i: number) => `${v.test_code}-${v.analyte ?? ''}-${i}`;
  if (nowCritical.length > 0) {
    return (
      <>
        {replaced ? <p><strong>{C.onReplaced(raised.version, now.version, dateOf(raised.superseded_at))}</strong></p>
          : <p>{C.onReport(raised.version)}</p>}
        <h3>{C.values}</h3>
        <div className="values" data-testid="critical-values">
          {nowCritical.map((v, i) => <ResultValue key={key(v, i)} value={v} />)}
        </div>
      </>
    );
  }
  if (replaced) {
    const was = criticalOf(raised);
    return (
      <>
        {now.values.length === 0 ? <p><strong>{C.noValuesReplacement}</strong></p> : (
          <p><strong>{C.replacedNoCritical(now.version, raised.version,
            now.correction_reason ? CORRECTION_REASON_TEXT[now.correction_reason] : C.noReason)}</strong></p>
        )}
        <h3>{C.values}</h3>
        <div className="values" data-testid="critical-values">
          {was.length > 0 ? (
            <div className="value-superseded">
              <p className="value-mark"><Icon name="cross" /> {C.replacedValues(raised.version)}</p>
              {was.map((v, i) => <ResultValue key={key(v, i)} value={v} />)}
            </div>
          ) : null}
          {now.values.map((v, i) => <ResultValue key={key(v, i)} value={v} />)}
        </div>
        <Pdf orderId={orderId} report={now} />
      </>
    );
  }
  return (
    <>
      <p>{C.onReport(raised.version)}</p>
      <p><strong>{now.values.length === 0 ? C.noValuesAtAll : C.noCriticalValue}</strong></p>
      <div className="values" data-testid="critical-values">
        {now.values.map((v, i) => <ResultValue key={key(v, i)} value={v} />)}
      </div>
      <Pdf orderId={orderId} report={now} />
    </>
  );
}

export function CriticalPanel({ orderId, alert, results, reading, onShow, mayAcknowledge, onAcknowledged, forWhom, testNames = {} }: {
  orderId: string;
  alert: Schemas['CriticalAlertOut'];
  /** The results read by a person's press (null until then, and again once the order says they changed — AA-1). */
  results: Schemas['ResultsOut'] | null;
  reading: boolean;
  onShow: () => void;
  mayAcknowledge: boolean;
  onAcknowledged: () => void;
  /** UX3-10: "Order ABCD-1234 for Meera Iyer." — said first in the acknowledge dialog. */
  forWhom?: string;
  testNames?: Record<string, string>;
}) {
  const [asking, setAsking] = useState(false);
  const write = useWrite();

  if (alert.closed_reason === 'WITHDRAWN') {
    return <p className="notice tone-neutral"><Icon name="info" /> {C.closedWithdrawn}</p>;
  }
  if (alert.acknowledged_at) {
    const who = (alert.acknowledged_role && C.roles[alert.acknowledged_role]) || C.someone;
    return <p className="notice tone-ok"><Icon name="check" /> {C.acknowledged(who)} <IndiaTime iso={alert.acknowledged_at} /></p>;
  }

  const { raised, now } = results ? alertReports(results.reports, alert.report_id) : {};
  // AA-1: the alert's report must be in the read and its version in force must be CURRENT — else nothing is offered.
  const readable = raised && now && now.status === 'CURRENT' ? { raised, now } : null;
  const tests = readable ? readable.now.tests.map((t) => testNames[t] ?? t).join(', ') : '';

  function acknowledge() {
    void write.run(async () => {
      await api('POST', apiPath`/api/v1/orders/${orderId}/critical-alerts/acknowledge`);
      setAsking(false);
      onAcknowledged();
    });
  }

  // UX2-13: the confirmation dialog sits OUTSIDE the alert region (after it, and a portal).
  return (
    <>
    <section role="alert" aria-live="assertive" aria-label={C.title} className="notice tone-critical" data-testid="critical-panel">
      <Icon name="critical" />
      <div>
        <h2>{C.title}</h2>
        <p>{C.raised}: <IndiaTime iso={alert.raised_at} /></p>
        {alert.escalated_at ? <p>{C.escalated(alert.escalated_to)} <IndiaTime iso={alert.escalated_at} /></p>
          : <p>{C.escalateDue} <IndiaTime iso={alert.escalate_due_at} /></p>}
        {alert.escalation_reached_nobody ? <p>{C.reachedNobody}</p> : null}
        {!readable ? (
          <>
            {results ? <p><strong>{C.notInRead}</strong></p> : null}
            <button type="button" className="primary" disabled={reading} onClick={onShow}>{C.show}</button>
          </>
        ) : (
          <>
            <AlertReport orderId={orderId} raised={readable.raised} now={readable.now} />
            {mayAcknowledge ? (
              <button type="button" className="primary" onClick={() => { write.setError(null); setAsking(true); }}>{C.acknowledge}</button>
            ) : <p><strong>{C.onlyDoctor}</strong></p>}
          </>
        )}
        <ErrorNotice error={asking ? null : write.error} />
      </div>
    </section>
    <ConfirmDialog open={asking} title={C.acknowledgeTitle} confirmLabel={C.acknowledgeConfirm} busy={write.busy}
      onConfirm={acknowledge} onCancel={() => setAsking(false)} error={write.error}>
      {forWhom ? <p><strong>{forWhom}</strong></p> : null}
      {tests ? <p>{C.acknowledgeWhat(tests)}</p> : null}
      <p>{C.acknowledgeBody}</p>
    </ConfirmDialog>
    </>
  );
}
