/**
 * "Add these results to my ABHA record?" for this order (plan WEB A21; GET/POST /api/v1/patient/order/abha —
 * backend/app/results/router_patient.py, POST …/abha/verify/start|confirm — backend/app/abdm/router_verify.py).
 *
 * ★ The answer is a separate, explicit choice: two radio buttons with NO default; "Save" stays disabled until one is
 *   chosen (design §8.2, W-9). The latest answer counts; the API's `question` and `message` are shown as sent.
 * ★ "Confirm your own ABHA" is offered only on an order sent WITHOUT one (`reason` NO_ABHA_NUMBER). The confirm step
 *   sends `agree` ONLY when the person chose an answer there; otherwise it is omitted.
 * ★ Plan WEB D1: "Confirm the ABHA on this order" — while the API waits for it (`publish_status`
 *   WAITING_FOR_ABHA_CHECK, its message asks for exactly this step), the ABHA the ORDER carries is checked: start sends
 *   only `{method}` (the number when the order has one, else its address), nothing is typed, and no answer is sent
 *   with the code (the question above was already answered).
 * ★ ABDM switched off answers 409 ABDM_OFF: the confirm step is hidden for the rest of the visit (no route says ahead).
 */
import { useState, type FormEvent, type ReactNode } from 'react';
import { api } from '../../api/client';
import type { Schemas } from '../../api/types';
import { formatIST } from '../../format/time';
import { PT } from '../../text/patient';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { messageOf, useWrite } from '../../ui/useWrite';
import { noImplicitSubmit } from '../../ui/form';
import type { ApiError } from '../../api/errors';

type Abha = Schemas['AbhaOut'];
type Choice = 'yes' | 'no' | null;

/** Our words where the API's sentence is written for integrators, or where it must never hint whether an ABHA exists. */
function abhaMessage(e: ApiError): string {
  switch (e.code) {
    case 'ABHA_OTP_WRONG':
    case 'ABHA_ATTEMPT_USED':
    case 'ABHA_ATTEMPT_EXPIRED':
    case 'ATTEMPT_NOT_FOUND': return PT.abhaWrongCode;
    case 'TOO_MANY_ABHA_CODES': return PT.abhaTooManyCodes;
    case 'ABHA_SERVICE_UNAVAILABLE':
    case 'ABDM_ERROR': return PT.abhaUnavailable;
    case 'ABHA_SELF_LINK_NEEDS_KYC': return PT.abhaNeedsKyc;
    case 'ABHA_SELF_LINK_NEEDS_DOB': return PT.abhaNeedsDob;
    default: return messageOf(e);
  }
}

function Problem({ error }: { error: ApiError | null }) {
  if (!error) return null;
  return <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{abhaMessage(error)}</p></div>;
}

function YesNo({ name, legend, hint, value, onChange, later = false, before }: {
  name: string; legend: string; hint?: string; value: Choice; onChange(c: Choice): void;
  /** Offer "Answer later" (the optional answer in the confirm step can be cleared again — UX-35). */
  later?: boolean;
  /** Said before the choices (what "no" can and cannot do once results were added — Y-10). */
  before?: ReactNode;
}) {
  return (
    <fieldset>
      <legend>{legend}</legend>
      {hint ? <p className="hint">{hint}</p> : null}
      {before}
      <label className="block"><input type="radio" name={name} checked={value === 'yes'} onChange={() => onChange('yes')} /> {PT.abhaYes}</label>
      <label className="block"><input type="radio" name={name} checked={value === 'no'} onChange={() => onChange('no')} /> {PT.abhaNo}</label>
      {later ? <label className="block"><input type="radio" name={name} checked={value === null}
        onChange={() => onChange(null)} /> {PT.abhaLater}</label> : null}
    </fieldset>
  );
}

type Method = 'ABHA_NUMBER' | 'ABHA_ADDRESS';

function ConfirmOwnAbha({ onDone, onOff, orderMethod = null }: {
  onDone(a: Abha): void; onOff(): void;
  /** D1: check the ABHA the order carries by this method (nothing typed, no answer sent) instead of naming one's own. */
  orderMethod?: Method | null;
}) {
  const [method, setMethod] = useState<Method>('ABHA_NUMBER');
  const [abha, setAbha] = useState('');
  const [attempt, setAttempt] = useState<Schemas['VerifyStartOut'] | null>(null);
  const [otp, setOtp] = useState('');
  const [choice, setChoice] = useState<Choice>(null);
  const [otpError, setOtpError] = useState<string | null>(null);
  const write = useWrite();

  function failed(e: unknown) {
    if ((e as ApiError).code === 'ABDM_OFF') onOff();
    throw e;
  }

  function start(e: FormEvent) {
    e.preventDefault();
    const value = abha.trim();
    if (!orderMethod && !value) return;
    const body = orderMethod ? { method: orderMethod }
      : method === 'ABHA_NUMBER' ? { method, abha_number: value } : { method, abha_address: value };
    void write.run(async () => {
      try {
        setAttempt(await api<Schemas['VerifyStartOut']>('POST', '/api/v1/patient/order/abha/verify/start',
          { auth: 'patient', body }));
        setOtp('');
      } catch (err) { failed(err); }
    });
  }

  function confirm(e: FormEvent) {
    e.preventDefault();
    if (!attempt) return;
    // The server wants exactly 6 digits (API-27): said here, not as "Request is not valid".
    if (!/^\d{6}$/.test(otp.trim())) { setOtpError(PT.codeInvalid); return; }
    setOtpError(null);
    // `agree` only when the person chose here — never a default (W-9).
    const body: Record<string, unknown> = { attempt_id: attempt.attempt_id, otp: otp.trim() };
    if (!orderMethod && choice !== null) body.agree = choice === 'yes';
    void write.run(async () => {
      try {
        const out = await api<Schemas['VerifyOut']>('POST', '/api/v1/patient/order/abha/verify/confirm',
          { auth: 'patient', body });
        onDone(out.abha);
      } catch (err) { failed(err); }
    });
  }

  return (
    <section aria-labelledby="confirm-abha">
      <h3 id="confirm-abha">{orderMethod ? PT.confirmOrderTitle : PT.confirmTitle}</h3>
      <p>{orderMethod ? PT.confirmOrderExplain : PT.confirmExplain}</p>
      {!attempt && orderMethod ? (
        <form onSubmit={start} noValidate onKeyDown={noImplicitSubmit}>
          <button type="submit" disabled={write.busy}>{PT.sendAbhaCode}</button>
        </form>
      ) : !attempt ? (
        <form onSubmit={start} noValidate onKeyDown={noImplicitSubmit}>
          <fieldset>
            <legend>{PT.confirmMethod}</legend>
            <label><input type="radio" name="abha-method" checked={method === 'ABHA_NUMBER'}
              onChange={() => setMethod('ABHA_NUMBER')} /> {PT.methodNumber}</label>
            <label><input type="radio" name="abha-method" checked={method === 'ABHA_ADDRESS'}
              onChange={() => setMethod('ABHA_ADDRESS')} /> {PT.methodAddress}</label>
          </fieldset>
          <Field label={method === 'ABHA_NUMBER' ? PT.abhaNumber : PT.abhaAddress} required>
            {(p) => <input {...p} value={abha} autoComplete="off" maxLength={method === 'ABHA_NUMBER' ? 17 : 64}
              inputMode={method === 'ABHA_NUMBER' ? 'numeric' : 'email'} onChange={(e) => setAbha(e.target.value)} />}
          </Field>
          <button type="submit" disabled={write.busy || !abha.trim()}>{PT.sendAbhaCode}</button>
        </form>
      ) : (
        <form onSubmit={confirm} noValidate onKeyDown={noImplicitSubmit}>
          <p role="status">{PT.abhaCodeSent(attempt.sent_to)}</p>
          <Field label={PT.abhaCode} required error={otpError}>
            {(p) => <input {...p} value={otp} inputMode="numeric" autoComplete="one-time-code"
              onChange={(e) => setOtp(e.target.value.replace(/\s/g, '').slice(0, 6))} />}
          </Field>
          {orderMethod ? null : (
            <>
              <YesNo name="abha-also" legend={PT.abhaAlsoAdd} hint={PT.abhaAlsoAddHint} value={choice} onChange={setChoice}
                later />
              <p className="hint">{PT.confirmAnswerNote}</p>
            </>
          )}
          <button type="submit" className="primary" disabled={write.busy}>{PT.confirmAbha}</button>
          <button type="button" disabled={write.busy} onClick={() => setAttempt(null)}>{PT.sendAbhaCode}</button>
        </form>
      )}
      <Problem error={write.error} />
    </section>
  );
}

function AbhaView({ abha, onChange }: { abha: Abha; onChange(a: Abha): void }) {
  const [choice, setChoice] = useState<Choice>(null);
  const [abdmOff, setAbdmOff] = useState(false);
  const [verified, setVerified] = useState(false);
  const write = useWrite();
  const waiting = abha.publish_status === 'WAITING_FOR_YOUR_ANSWER';

  function save(e: FormEvent) {
    e.preventDefault();
    if (choice === null) return;
    void write.run(async () => {
      onChange(await api<Abha>('POST', '/api/v1/patient/order/abha', { auth: 'patient', body: { agree: choice === 'yes' } }));
      setChoice(null);
    });
  }

  const mask = abha.abha_mask ?? abha.abha_address_mask;
  // D1: the API waits for the check of the ABHA the order carries — offer exactly that step (never a dead end).
  const orderMethod: Method | null = abha.publish_status === 'WAITING_FOR_ABHA_CHECK' && !abha.abha_verified
    ? (abha.abha_mask ? 'ABHA_NUMBER' : abha.abha_address_mask ? 'ABHA_ADDRESS' : null) : null;
  // Results already added (or being added) stay: "no" stops further sending only — said BEFORE the answer (Y-10).
  const alreadyAdded = abha.publish_status === 'ADDING' || abha.publish_status === 'ADDED';
  return (
    <section aria-labelledby="abha-title" className="abha">
      <h2 id="abha-title">{PT.abhaTitle}</h2>
      {mask ? <p className="mono">{PT.abhaOnOrder(mask)}</p> : null}
      {verified ? <p role="status" className="notice tone-ok"><Icon name="check" /> {PT.abhaVerified}</p> : null}
      {abha.can_add && abha.question ? (
        <form onSubmit={save} onKeyDown={noImplicitSubmit} className={waiting ? 'notice tone-warning' : undefined}
          data-testid="abha-question">
          {waiting ? <p><Icon name="alert" /> <strong>{PT.abhaWaiting}</strong></p> : null}
          <div className="abha-explain">
            <p>{PT.abhaWhat}</p>
            <p>{PT.abhaYesMeans}</p>
            <p>{PT.abhaNoMeans}</p>
          </div>
          <YesNo name="abha-answer" legend={abha.question} value={choice} onChange={setChoice}
            before={alreadyAdded ? <p className="notice tone-warning"><Icon name="alert" /> {PT.abhaAlreadyAdded}</p> : null} />
          <button type="submit" className="primary" disabled={write.busy || choice === null}>{PT.abhaSave}</button>
          {abha.decision && abha.recorded_at ? (
            <p className="hint">{PT.abhaAnswered(abha.decision === 'AGREED', formatIST(abha.recorded_at))}</p>
          ) : null}
          <p className="hint">{PT.abhaChange}</p>
        </form>
      ) : null}
      <p role="status" data-testid="abha-message">{abha.message}</p>
      <Problem error={write.error} />
      {abha.reason === 'NO_ABHA_NUMBER' || orderMethod ? (
        abdmOff ? <p className="muted">{PT.abhaOff}</p>
          : <ConfirmOwnAbha key={orderMethod ?? 'own'} orderMethod={orderMethod} onOff={() => setAbdmOff(true)}
            onDone={(a) => { setVerified(true); onChange(a); }} />
      ) : null}
    </section>
  );
}

export function PatientAbha() {
  const read = useApi<Abha>((signal) => api<Abha>('GET', '/api/v1/patient/order/abha', { auth: 'patient', signal }), [],
    { isEmpty: () => false });
  const [latest, setLatest] = useState<Abha | null>(null);
  return (
    <StateView result={read}>
      {(fresh) => <AbhaView abha={latest ?? fresh} onChange={setLatest} />}
    </StateView>
  );
}
