/**
 * The patient's one order (plan WEB A20; GET /api/v1/patient/order — backend/app/orders/router_patient.py:_view).
 * The page renders the API's own sentences as sent (`notice`, `suggestion.text`, and B2's `ordered_by_text`,
 * `consent_basis_text`; `ask_about_text` — "whom to ask", a phrase — inside "Questions about this order? Ask ….")
 * and offers only what the `can_*` flags allow. `get_new_link_text` is NOT shown here: it names a button ("Text me a
 * new link") this live page does not have (web review r2, Z-9) — the page's own `liveNewLink` sentence says where it is. "Order reference" (short_ref) and "Code to show at the lab" are labelled apart.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api } from '../../api/client';
import type { OrderStatus, Schemas } from '../../api/types';
import { formatPaise } from '../../format/money';
import { usePatient } from '../../patient/PatientProvider';
import { PT } from '../../text/patient';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Icon } from '../../ui/Icon';
import { LabCode, OrderReference } from '../../ui/OrderCode';
import { scriptLang } from '../../ui/PersonName';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { PatientLabs, hoursText } from './PatientLabs';
import { isStale, patientMessage } from './patientErrors';

type Order = Schemas['PatientOrderOut'];
/** Typed by the generated enum: a new backend status fails `tsc` here (DONT-DO #56). */
const STATUS: Record<OrderStatus, string> = PT.statuses;

function LabCard({ lab }: { lab: Schemas['PatientLabOut'] }) {
  return (
    <div className="lab-card">
      <strong dir="auto" lang={scriptLang(lab.name)}>{lab.name}</strong>
      <p className="muted">
        <span dir="auto">{[lab.address.line1, lab.address.line2, lab.address.city, lab.address.pincode]
          .map((v) => v ?? '').join(', ').replace(/(, )+/g, ', ').replace(/^, |, $/g, '')}</span>
        {' · '}{PT.hours}: {hoursText(lab.opening_hours)}
      </p>
    </div>
  );
}

/**
 * After a choice, say so where the patient is looking (web review r1, Y-8 / UX-4): the list is replaced by "Your test
 * will be done at <lab>" (focused), and another lab needs an explicit "Choose another lab" that warns first — choosing
 * again MOVES the order and tells the first lab.
 */
function ChosenLab({ lab, fresh, onReopen }: { lab: string; fresh: boolean; onReopen(): void }) {
  const ref = useRef<HTMLDivElement>(null);
  const [asking, setAsking] = useState(false);
  useEffect(() => { if (fresh) ref.current?.focus(); }, [fresh]);
  return (
    <div ref={ref} role="status" tabIndex={-1} className="notice tone-ok">
      <Icon name="check" />
      <div>
        <p><strong dir="auto">{PT.chosenAt(lab)}</strong></p>
        <p>{PT.chosenNext}</p>
        <button type="button" onClick={() => setAsking(true)}>{PT.chooseAnother}</button>
      </div>
      <ConfirmDialog open={asking} title={PT.chooseAnotherTitle} confirmLabel={PT.chooseAnotherConfirm}
        onConfirm={() => { setAsking(false); onReopen(); }} onCancel={() => setAsking(false)}>
        <p>{PT.chooseAnotherBody(lab)}</p>
      </ConfirmDialog>
    </div>
  );
}

export function OrderView({ order, onChanged, refresh, results }: {
  order: Order; onChanged(o: Order): void; refresh(): Promise<void>; results?: ReactNode;
}) {
  const [code, setCode] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [freshChoice, setFreshChoice] = useState(false);
  const [reopened, setReopened] = useState(false);
  const [stale, setStale] = useState(false);
  const write = useWrite();
  const cancelled = order.status === 'CANCELLED';
  // Results first when there are results: the critical notice must not sit several screens down (UX-22).
  const resultsFirst = order.results_available;

  /** The order changed under the page: read it again (in the background — an open dialog keeps its message). */
  async function failedWith(e: unknown): Promise<never> {
    const err = e as Parameters<typeof isStale>[0];
    if (err && typeof err === 'object' && 'status' in err && isStale(err)) {
      setStale(true);
      await refresh().catch(() => undefined);
    }
    throw e;
  }

  function confirmSuggestion() {
    void write.run(async () => {
      try {
        onChanged(await api<Order>('POST', '/api/v1/patient/order/confirm', { auth: 'patient' }));
      } catch (e) { await failedWith(e); }
    });
  }

  function decideLater() {
    void write.run(async () => {
      try {
        const out = await api<Schemas['CodeOut']>('POST', '/api/v1/patient/order/decide-later', { auth: 'patient' });
        setCode(out.order_code);
        // Read the order again: the suggestion and its button may no longer apply (API-25).
        await refresh().catch(() => undefined);
      } catch (e) { await failedWith(e); }
    });
  }

  function cancel() {
    void write.run(async () => {
      try {
        const out = await api<Order>('POST', '/api/v1/patient/order/cancel', { auth: 'patient' });
        setCancelling(false);
        setCode(null);
        onChanged(out);
      } catch (e) { await failedWith(e); }
    });
  }

  const showChosen = order.can_choose_lab && order.lab !== null && !reopened;
  return (
    <>
      <h1 id="page-title" tabIndex={-1}>{PT.title}</h1>
      <p><OrderReference value={order.short_ref} /></p>
      {/* Who ordered, in the API's words (B2): never "you ordered" to an adult relative who ordered nothing. */}
      <p data-testid="ordered-by"><span dir="auto">{order.ordered_by_text}</span>
        {order.clinic_name ? <span className="muted" dir="auto"> · {order.clinic_name}</span> : null}</p>
      {order.consent_basis_text ? (
        <p className="muted" dir="auto" data-testid="consent-basis-order">{order.consent_basis_text}</p>
      ) : null}
      {stale ? <p role="status" className="notice tone-info"><Icon name="info" /> {PT.staleRead}</p> : null}
      {resultsFirst ? results : null}
      <dl className="facts">
        <dt>{PT.status}</dt><dd data-testid="patient-status">{STATUS[order.status]}</dd>
        <dt>{PT.tests}</dt>
        <dd><ul className="plain-list">{order.tests.map((t) => <li key={t.code} dir="auto">{t.name}</li>)}</ul></dd>
      </dl>
      <p dir="auto">{PT.askAbout(order.ask_about_text)}</p>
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

      {showChosen && order.lab ? (
        <ChosenLab lab={order.lab.name} fresh={freshChoice} onReopen={() => { setReopened(true); setFreshChoice(false); }} />
      ) : null}
      {order.can_choose_lab && !showChosen ? (
        <section aria-labelledby="choose">
          <h2 id="choose">{PT.chooseTitle}</h2>
          <PatientLabs tests={order.tests} canDecideLater={order.can_decide_later}
            onStale={() => { setStale(true); return refresh(); }}
            onChosen={(o) => { setCode(null); setReopened(false); setFreshChoice(true); onChanged(o); }} />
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

      {resultsFirst ? null : results}

      {cancelling ? null : <ErrorNotice error={write.error && isStale(write.error) ? null : write.error} />}
      {order.can_cancel ? (
        <p><button type="button" className="danger" disabled={write.busy} onClick={() => { write.setError(null); setCancelling(true); }}>{PT.cancel}</button></p>
      ) : null}
      <ConfirmDialog open={cancelling} title={PT.cancelTitle} confirmLabel={PT.cancelConfirm} danger busy={write.busy}
        onConfirm={cancel} onCancel={() => setCancelling(false)} error={write.error ? patientMessage(write.error) : null}>
        <p>{PT.cancelBody}</p>
      </ConfirmDialog>
    </>
  );
}

export function PatientOrder({ results }: { results?: (order: Order) => ReactNode } = {}) {
  const { endVisit } = usePatient();
  const [changed, setChanged] = useState<Order | null>(null);
  const read = useApi<Order>((signal) => api<Order>('GET', '/api/v1/patient/order', { auth: 'patient', signal }), []);
  // A re-read that keeps the page (and an open dialog's message) on screen.
  const refresh = async () => { setChanged(await api<Order>('GET', '/api/v1/patient/order', { auth: 'patient' })); };
  return (
    <section aria-labelledby="page-title" className="patient-page">
      <StateView result={read}>
        {(fresh) => {
          const order = changed ?? fresh;
          return <OrderView order={order} onChanged={setChanged} refresh={refresh} results={results?.(order)} />;
        }}
      </StateView>
      <p><button type="button" onClick={endVisit}>{PT.endVisit}</button></p>
      {/* Z-9: the API's get_new_link_text names a button ("Text me a new link") this live page does not have — the page
          says where that button is (the page this link opens once it stops working), and whom to ask. */}
      {read.data ? <p className="hint" dir="auto">{PT.liveNewLink((changed ?? read.data).ask_about_text)}</p> : null}
    </section>
  );
}
