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
import { ConfirmDialog } from './ConfirmDialog';
import { ErrorNotice } from './ErrorNotice';
import { Icon } from './Icon';
import { IndiaTime } from './IndiaTime';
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

export function CriticalPanel({ orderId, alert, results, reading, onShow, mayAcknowledge, onAcknowledged }: {
  orderId: string;
  alert: Schemas['CriticalAlertOut'];
  /** The results read by a person's press (null until then). */
  results: Schemas['ResultsOut'] | null;
  reading: boolean;
  onShow: () => void;
  mayAcknowledge: boolean;
  onAcknowledged: () => void;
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
  const values = now ? now.values.filter((v) => v.flag && CRITICAL_FLAGS.has(v.flag)) : [];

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
        {!results ? (
          <button type="button" className="primary" disabled={reading} onClick={onShow}>{C.show}</button>
        ) : (
          <>
            {raised && now && raised.id !== now.id
              ? <p><strong>{C.onReplaced(raised.version, now.version, dateOf(raised.superseded_at))}</strong></p>
              : raised ? <p>{C.onReport(raised.version)}</p> : null}
            <h3>{C.values}</h3>
            <div className="values" data-testid="critical-values">
              {values.length === 0 ? <p>{now && now.values.length === 0
                ? (raised && raised.id !== now.id ? C.noValuesReplacement : C.noValuesAtAll) : C.noCriticalValue}</p>
                : values.map((v, i) => <ResultValue key={`${v.test_code}-${v.analyte ?? ''}-${i}`} value={v} />)}
            </div>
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
      <p>{C.acknowledgeBody}</p>
    </ConfirmDialog>
    </>
  );
}
