/**
 * The critical result as the LAB sees it (plan WEB A17; design §4.2a; LabOrderOut.critical_alert —
 * backend/app/orders/schemas.py CriticalAlertOut). While the clinic has not acknowledged it: a non-dismissable
 * `role="alert"` box (never a toast) saying to phone the clinic, with the raise time and the escalation time (due, or
 * done and to how many people) in IST, and — when the escalation texts reached nobody — that the lab must phone the
 * clinic itself. An order with NO doctor (a family app's order): phone the PATIENT, then "Patient contacted"
 * (POST …/critical-alerts/patient-contacted), asked first. Also the "overdue" marker (results later than expected).
 */
import { useState } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { LT } from '../../text/lab';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { Icon } from '../../ui/Icon';
import { IndiaTime } from '../../ui/IndiaTime';
import { PhoneLink } from '../../ui/PhoneLink';
import { asApiError, useWrite } from '../../ui/useWrite';

const T = LT.alert;

export function OverdueMarker({ overdue }: { overdue: boolean }) {
  if (!overdue) return null;
  return <p className="badge tone-warning" data-testid="overdue"><Icon name="clock" />{T.overdue}</p>;
}

export function LabAlertBox({ orderId, alert, onChanged, clinicName, clinicPhone, patientPhone, forWhom }: {
  orderId: string; alert: Schemas['CriticalAlertOut'] | null | undefined; onChanged: () => void;
  /** Web review r3 (UX3-10): "Order ABCD-1234 for Meera Iyer." — said first in the dialog that closes the alert. */
  forWhom?: string;
  /** Web review r2 (Z-5): the clinic's registered phone (sent only while the alert is open) and the patient's phone. */
  clinicName?: string | null; clinicPhone?: string | null; patientPhone?: string | null;
}) {
  const [asking, setAsking] = useState(false);
  const [done, setDone] = useState(false);
  const write = useWrite();
  if (!alert) return null;
  if (alert.closed_reason === 'WITHDRAWN') {
    return <p className="notice tone-neutral" data-testid="lab-alert"><Icon name="info" /> {T.closedWithdrawn}</p>;
  }
  if (alert.acknowledged_at) {
    const who = (alert.acknowledged_role && T.roles[alert.acknowledged_role]) || T.someone;
    return (
      <p className="notice tone-ok" data-testid="lab-alert">
        <Icon name="check" /> {T.acknowledged(who)} <IndiaTime iso={alert.acknowledged_at} />
        {done ? <span role="status"> {T.contactedDone}</span> : null}
      </p>
    );
  }

  function contacted() {
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/lab/orders/${orderId}/critical-alerts/patient-contacted`);
      } catch (e) {
        // Somebody recorded it first, or it closed: the re-read shows who — never an error (API2-15).
        const err = asApiError(e);
        if (err.code !== 'ALREADY_ACKNOWLEDGED' && err.code !== 'NO_OPEN_CRITICAL_ALERT') throw err;
      }
      setAsking(false);
      setDone(true);
      onChanged();
    });
  }

  const call = alert.no_doctor
    ? (patientPhone ? <p><PhoneLink phone={patientPhone} label={T.callPatient} /></p> : <p>{T.noPatientPhone}</p>)
    : (clinicPhone ? <p><PhoneLink phone={clinicPhone} label={(n) => T.callClinic(clinicName ?? '', n)} /></p>
      : <p>{T.noClinicPhone}</p>);
  // UX2-13: the confirmation dialog is rendered OUTSIDE the alert region (a portal) and after it in the tree.
  return (
    <>
    <div role="alert" aria-live="assertive" className="notice tone-critical" data-testid="lab-alert">
      <Icon name="critical" />
      <div>
        <h2>{T.title}</h2>
        <p><strong>{alert.no_doctor ? T.openNoDoctor : T.open}</strong></p>
        {call}
        <p>{T.raised}: <IndiaTime iso={alert.raised_at} /></p>
        {alert.escalated_at ? <p>{T.escalated(alert.escalated_to)} <IndiaTime iso={alert.escalated_at} /></p>
          : alert.no_doctor ? null : <p>{T.escalateDue} <IndiaTime iso={alert.escalate_due_at} /></p>}
        {alert.escalation_reached_nobody ? <p><strong>{T.reachedNobody}</strong></p> : null}
        {alert.no_doctor ? (
          <button type="button" className="primary" onClick={() => { write.setError(null); setAsking(true); }}>{T.contacted}</button>
        ) : null}
      </div>
    </div>
    <ConfirmDialog open={asking} title={T.contactedTitle} confirmLabel={T.contactedConfirm} busy={write.busy}
      onConfirm={contacted} onCancel={() => setAsking(false)} error={write.error}>
      {forWhom ? <p><strong>{forWhom}</strong></p> : null}
      <p>{T.contactedBody}</p>
    </ConfirmDialog>
    </>
  );
}
