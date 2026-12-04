/**
 * The operator's wrong-ABHA mark (plan WEB A24; POST /api/v1/admin/abdm/orders/{id}/wrong-abha — backend/app/abdm/
 * router_admin.py:wrong_abha → correction.mark_wrong_abha). A reason CODE only (no free text can carry a patient
 * detail), after a confirmation. 409 NOTHING_BOUND and LINK_IN_FLIGHT are explained.
 * Web review r3 (UX3-10): the mark cannot be undone, so the page first READS the order (the support view, GET
 * /api/v1/admin/orders/{id} — audited) and the dialog names its reference, state and date; an unknown id never opens
 * it. The support view is patient-free by design (plan WEB B6): no name or ABHA mask is shown to the operator here.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath, isUuid } from '../../api/path';
import type { WrongAbhaMarked, WrongAbhaReason } from '../../api/admin-types';
import { formatOrderCode } from '../../format/codes';
import { formatIST } from '../../format/time';
import { OT, type Op } from '../../text/operator';
import { STATUS_TEXT } from '../../text/statuses';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { answerKnown } from '../../ui/intent';
import { asApiError, useWrite } from '../../ui/useWrite';

const W = OT.wrongAbha;
const REASONS = Object.keys(W.reasons) as WrongAbhaReason[];

export function WrongAbha() {
  const [orderId, setOrderId] = useState('');
  const [reason, setReason] = useState<WrongAbhaReason | ''>('');
  const [idError, setIdError] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [unconfirmed, setUnconfirmed] = useState(false);
  const [order, setOrder] = useState<Op['SupportOrder'] | null>(null);
  const write = useWrite();
  const reading = useWrite();

  function ask(e: FormEvent) {
    e.preventDefault();
    const id = orderId.trim();
    if (!isUuid(id)) { setIdError(W.badId); return; }
    setIdError(null);
    if (!reason) return;
    write.setError(null);
    setUnconfirmed(false);
    setOrder(null);
    // UX3-10: read the order first — the dialog names what the irreversible mark acts on.
    void reading.run(async () => {
      let found: Op['SupportOrder'];
      try {
        found = await api<Op['SupportOrder']>('GET', apiPath`/api/v1/admin/orders/${id}`);
      } catch (err) {
        if (asApiError(err).status === 404) { setIdError(W.unknownOrder); return; }
        throw err;
      }
      setOrder(found);
      setAsking(true);
    });
  }

  function mark() {
    const id = orderId.trim();
    setDone(null);
    void write.run(async () => {
      let out: WrongAbhaMarked;
      try {
        out = await api<WrongAbhaMarked>('POST', apiPath`/api/v1/admin/abdm/orders/${id}/wrong-abha`,
          { body: { reason_code: reason } });
      } catch (err) {
        if (answerKnown(err)) throw err;
        // API2-27: the answer was lost — the mark may have landed; a retry would then answer NOTHING_BOUND.
        setAsking(false);
        setUnconfirmed(true);
        return;
      }
      setAsking(false);
      setDone(W.done(out.care_contexts_marked, out.bindings_released, out.transfers_cancelled));
    });
  }

  const special = write.error?.code === 'NOTHING_BOUND' ? W.nothingBound
    : write.error?.code === 'LINK_IN_FLIGHT' ? W.inFlight : null;
  return (
    <section aria-labelledby="wrong-abha">
      <h2 id="wrong-abha">{W.title}</h2>
      <p>{W.explain}</p>
      <form onSubmit={ask} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={W.order} required error={idError}>
          {(p) => <input {...p} value={orderId} className="mono" autoComplete="off" onChange={(e) => setOrderId(e.target.value)} />}
        </Field>
        <Field label={W.reason} required>
          {(p) => <select {...p} value={reason} onChange={(e) => setReason(e.target.value as WrongAbhaReason)}>
            <option value="">—</option>
            {REASONS.map((r) => <option key={r} value={r}>{W.reasons[r]}</option>)}
          </select>}
        </Field>
        <button type="submit" className="danger" disabled={write.busy || reading.busy || !reason || !orderId.trim()}>{W.mark}</button>
      </form>
      <ErrorNotice error={reading.error} />
      {done ? <p role="status" className="notice tone-ok"><Icon name="check" /> {done}</p> : null}
      {unconfirmed ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{W.lost}</p></div> : null}
      {asking ? null : special ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{special}</p></div>
        : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking} title={W.confirmTitle} confirmLabel={W.mark} danger busy={write.busy}
        onConfirm={mark} onCancel={() => setAsking(false)} error={special ?? write.error}>
        {/* Names what it acts on (UX-12): the order and the reason in words. */}
        {order ? <p><strong>{W.confirmRead(formatOrderCode(order.short_ref), STATUS_TEXT[order.status].label,
          formatIST(order.created_at))}</strong></p> : null}
        <p className="mono">{W.confirmOrder(orderId.trim())}</p>
        <p>{W.confirmReason(reason ? W.reasons[reason] ?? reason : '')}</p>
        <p>{W.confirmBody}</p>
      </ConfirmDialog>
    </section>
  );
}
