/**
 * Critical results nobody acknowledged and whose escalation reached nobody, or keeps failing (plan WEB A23;
 * GET /api/v1/admin/critical-alerts — backend/app/results/router.py:critical_alerts_needing_the_operator, ids and times
 * only). Shown prominently (a count in an alert). A NO_DOCTOR row (a family app's order) can be closed by the operator
 * with one of the three reasons the API accepts; a doctor's order is closed only by the doctor or a clinic admin — the
 * page says so and offers no close. Read on open and on Refresh only (never on a timer). Each order id opens the
 * order support view (plan WEB C4, B6: ids, states, timeline — no patient detail); any order id can be typed too.
 */
import { useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router';
import { api } from '../../api/client';
import type { ApiError } from '../../api/errors';
import { apiPath, isUuid } from '../../api/path';
import type { OperatorCriticalAlert, OperatorCriticalAlerts } from '../../api/admin-types';
import { formatIST } from '../../format/time';
import { OT, type Op } from '../../text/operator';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { TEXT } from '../../text/en';

type Reason = Op['OperatorContactIn']['reason'];
const L = OT.alerts;
const REASONS = Object.keys(L.contactReasons) as Reason[];

function Row({ alert, onClosed, onAlreadyClosed }: { alert: OperatorCriticalAlert; onClosed(): void; onAlreadyClosed(): void }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState<Reason | ''>('');
  const [problem, setProblem] = useState<string | null>(null);
  const write = useWrite();

  function record() {
    // Never a silent no-op: a press without a reason says so in the dialog (UX-25).
    if (!reason) { setProblem(L.needReason); return; }
    setProblem(null);
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/admin/critical-alerts/${alert.order_id}/patient-contacted`, { body: { reason } });
      } catch (err) {
        // API2-25: someone else closed it meanwhile — close the dialog, read the list again and say so.
        const code = (err as ApiError).code;
        if (code !== 'ALREADY_ACKNOWLEDGED' && code !== 'NO_OPEN_CRITICAL_ALERT') throw err;
        setOpen(false);
        onAlreadyClosed();
        return;
      }
      setOpen(false);
      onClosed();
    });
  }

  return (
    <tr>
      <td className="mono"><Link to={`/operator/orders/${alert.order_id}`}>{alert.order_id}</Link></td>
      <td>{L.kinds[alert.kind] ?? alert.kind}</td>
      <td><Icon name="critical" /> {L.reasons[alert.reason] ?? alert.reason}</td>
      <td>{formatIST(alert.since)}</td>
      <td>
        {alert.kind === 'NO_DOCTOR' ? (
          <button type="button" onClick={() => { write.setError(null); setProblem(null); setOpen(true); }}>{L.contacted}</button>
        ) : <p className="hint">{L.doctorClose}</p>}
        {open ? null : <ErrorNotice error={write.error} />}
        <ConfirmDialog open={open} title={L.contactedTitle} confirmLabel={L.record} busy={write.busy}
          onConfirm={record} onCancel={() => setOpen(false)} error={problem ?? write.error}>
          <p className="mono">{L.contactedFor(alert.order_id)}</p>
          <fieldset>
            <legend>{L.contactedReason}</legend>
            {REASONS.map((r) => (
              <label key={r} className="block">
                <input type="radio" name={`reason-${alert.order_id}`} checked={reason === r} onChange={() => setReason(r)} /> {L.contactReasons[r]}
              </label>
            ))}
          </fieldset>
        </ConfirmDialog>
      </td>
    </tr>
  );
}

/** Any order's support view by its id (checked as a UUID before going there). */
function OpenOrder() {
  const navigate = useNavigate();
  const [typed, setTyped] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  function open(e: FormEvent) {
    e.preventDefault();
    const id = typed.trim();
    if (!isUuid(id)) { setProblem(OT.support.openBad); return; }
    setProblem(null);
    navigate(`/operator/orders/${id.toLowerCase()}`);
  }
  return (
    // implicit-submit: allowed — one id field that only opens a page (nothing is written)
    <form onSubmit={open} noValidate aria-labelledby="open-order">
      <h2 id="open-order">{OT.support.openTitle}</h2>
      <Field label={OT.support.openLabel} error={problem}>
        {(p) => <input {...p} className="mono" autoComplete="off" spellCheck={false} value={typed}
          onChange={(e) => setTyped(e.target.value)} />}
      </Field>
      <button type="submit">{OT.support.openButton}</button>
    </form>
  );
}

export default function CriticalAlerts({ title }: { title: string }) {
  const list = useApi<OperatorCriticalAlerts>((signal) => api('GET', '/api/v1/admin/critical-alerts', { signal }), []);
  const [closed, setClosed] = useState<'recorded' | 'already' | null>(null);
  return (
    <PageFrame title={title}>
      <p><button type="button" onClick={() => { setClosed(null); list.reload(); }}>{TEXT.orders.refresh}</button></p>
      <OpenOrder />
      {closed ? <p role="status" className="notice tone-ok"><Icon name="check" /> {closed === 'recorded' ? L.recorded
        : L.alreadyClosed}</p> : null}
      <StateView result={list} empty={<p>{L.none}</p>}>
        {(data) => (
          <>
            <div role="alert" className="notice tone-critical">
              <Icon name="critical" />
              <div><h2>{L.count(data.items.length)}</h2><p>{L.countHint}</p></div>
            </div>
            <div className="table-wrap"><table>
              <thead><tr><th scope="col">{L.order}</th><th scope="col">{L.kind}</th><th scope="col">{L.reason}</th>
                <th scope="col">{L.since}</th><th scope="col"><span className="sr-only">{L.contacted}</span></th></tr></thead>
              <tbody>
                {data.items.map((a) => <Row key={a.order_id} alert={a} onClosed={() => { setClosed('recorded'); list.reload(); }}
                  onAlreadyClosed={() => { setClosed('already'); list.reload(); }} />)}
              </tbody>
            </table></div>
          </>
        )}
      </StateView>
    </PageFrame>
  );
}
