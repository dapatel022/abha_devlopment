/**
 * The patient's one order (plan WEB A20; GET /api/v1/patient/order — backend/app/orders/router_patient.py:_view).
 * The page renders the API's own sentences as sent (`notice`, `suggestion.text`, `ordered_through`) and offers only
 * what the `can_*` flags allow. "Order reference" (short_ref) and "Code to show at the lab" are labelled apart.
 */
import { useState, type ReactNode } from 'react';
import { api } from '../../api/client';
import type { OrderStatus, Schemas } from '../../api/types';
import { formatPaise } from '../../format/money';
import { usePatient } from '../../patient/PatientProvider';
import { PT } from '../../text/patient';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Icon } from '../../ui/Icon';
import { LabCode, OrderReference } from '../../ui/OrderCode';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { PatientLabs, hoursText } from './PatientLabs';

type Order = Schemas['PatientOrderOut'];
/** Typed by the generated enum: a new backend status fails `tsc` here (DONT-DO #56). */
const STATUS: Record<OrderStatus, string> = PT.statuses;

function LabCard({ lab }: { lab: Schemas['PatientLabOut'] }) {
  return (
    <div className="lab-card">
      <strong dir="auto">{lab.name}</strong>
      <p className="muted">
        <span dir="auto">{[lab.address.line1, lab.address.line2, lab.address.city, lab.address.pincode]
          .map((v) => v ?? '').join(', ').replace(/(, )+/g, ', ').replace(/^, |, $/g, '')}</span>
        {' · '}{PT.hours}: {hoursText(lab.opening_hours)}
      </p>
    </div>
  );
}

export function OrderView({ order, onChanged, results }: {
  order: Order; onChanged(o: Order): void; results?: ReactNode;
}) {
  const [code, setCode] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const write = useWrite();
  const cancelled = order.status === 'CANCELLED';
  const orderer = order.ordered_through ? PT.orderedThrough(order.ordered_through)
    : PT.clinic(order.doctor_name, order.clinic_name);

  function confirmSuggestion() {
    void write.run(async () => {
      onChanged(await api<Order>('POST', '/api/v1/patient/order/confirm', { auth: 'patient' }));
    });
  }

  function decideLater() {
    void write.run(async () => {
      const out = await api<Schemas['CodeOut']>('POST', '/api/v1/patient/order/decide-later', { auth: 'patient' });
      setCode(out.order_code);
      onChanged({ ...order, status: out.status, code_active: true });
    });
  }

  function cancel() {
    void write.run(async () => {
      const out = await api<Order>('POST', '/api/v1/patient/order/cancel', { auth: 'patient' });
      setCancelling(false);
      setCode(null);
      onChanged(out);
    });
  }

  return (
    <>
      <h1 id="page-title">{PT.title}</h1>
      <p><OrderReference value={order.short_ref} /></p>
      <dl className="facts">
        <dt>{PT.status}</dt><dd data-testid="patient-status">{STATUS[order.status]}</dd>
        {orderer ? <><dt>{PT.orderedBy}</dt><dd dir="auto">{orderer}</dd></> : null}
        <dt>{PT.tests}</dt>
        <dd><ul>{order.tests.map((t) => <li key={t.code} dir="auto">{t.name}</li>)}</ul></dd>
      </dl>
      {order.notice ? (
        <div role="status" className="notice tone-warning"><Icon name="alert" /><p>{order.notice}</p></div>
      ) : null}
      {cancelled ? <div className="notice tone-info"><Icon name="info" /><p>{PT.cancelled}</p></div> : null}

      {order.lab ? (
        <section aria-labelledby="your-lab">
          <h2 id="your-lab">{PT.yourLab}</h2>
          <LabCard lab={order.lab} />
          {order.total_price_rupees !== null ? (
            <>
              <p>{PT.total}: <strong>{formatPaise(order.prices.reduce((n, p) => n + p.price_paise, 0))}</strong></p>
              <ul className="lab-prices">
                {order.prices.map((p) => (
                  <li key={p.code}><span dir="auto">{order.tests.find((t) => t.code === p.code)?.name ?? p.code}</span>{' '}
                    {formatPaise(p.price_paise)}</li>
                ))}
              </ul>
            </>
          ) : null}
        </section>
      ) : null}

      {order.suggestion ? (
        <section aria-labelledby="suggestion" className="notice tone-info">
          <h2 id="suggestion">{order.suggestion.text}</h2>
          <LabCard lab={order.suggestion.lab} />
          {order.can_confirm_suggestion ? (
            <button type="button" className="primary" disabled={write.busy} onClick={confirmSuggestion}>{PT.agree}</button>
          ) : null}
          {order.can_choose_lab ? <p className="hint">{PT.chooseOther}</p> : null}
        </section>
      ) : null}

      {code ? (
        <div role="status" className="notice tone-ok">
          <p><LabCode value={code} /></p>
          <p>{PT.codeIssued}</p>
        </div>
      ) : order.code_active && !cancelled ? <p className="notice tone-info">{PT.codeActive}</p> : null}

      {order.can_choose_lab ? (
        <section aria-labelledby="choose">
          <h2 id="choose">{PT.chooseTitle}</h2>
          <PatientLabs tests={order.tests} onChosen={(o) => { setCode(null); onChanged(o); }} />
        </section>
      ) : null}

      {order.can_decide_later ? (
        <section aria-labelledby="later">
          <h2 id="later">{PT.decideLater}</h2>
          <p>{PT.decideLaterExplain}</p>
          <button type="button" disabled={write.busy} onClick={decideLater}>
            {order.code_active ? PT.newCode : PT.decideLater}
          </button>
        </section>
      ) : null}

      {results}

      <ErrorNotice error={write.error} />
      {order.can_cancel ? (
        <p><button type="button" className="danger" disabled={write.busy} onClick={() => setCancelling(true)}>{PT.cancel}</button></p>
      ) : null}
      <ConfirmDialog open={cancelling} title={PT.cancelTitle} confirmLabel={PT.cancelConfirm} danger busy={write.busy}
        onConfirm={cancel} onCancel={() => setCancelling(false)}>
        <p>{PT.cancelBody}</p>
      </ConfirmDialog>
    </>
  );
}

export function PatientOrder({ results }: { results?: (order: Order) => ReactNode } = {}) {
  const { endVisit } = usePatient();
  const [changed, setChanged] = useState<Order | null>(null);
  const read = useApi<Order>((signal) => api<Order>('GET', '/api/v1/patient/order', { auth: 'patient', signal }), []);
  return (
    <section aria-labelledby="page-title" className="patient-page">
      <StateView result={read}>
        {(fresh) => {
          const order = changed ?? fresh;
          return <OrderView order={order} onChanged={setChanged} results={results?.(order)} />;
        }}
      </StateView>
      <p><button type="button" onClick={endVisit}>{PT.endVisit}</button></p>
    </section>
  );
}
