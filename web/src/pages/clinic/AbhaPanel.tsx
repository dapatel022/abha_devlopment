/**
 * The ABHA status of a clinic's order (plan WEB A12; GET /api/v1/orders/{id}/abha — backend/app/results/router.py,
 * the clinic's view: masks, `abha_binding`, `patient_answered` — NEVER the patient's answer; this page does not render
 * `decision` or `publish_status` even if they were sent). For a sender who may act (`viewer_actions.may_correct_abha`,
 * the same own-order rule as the routes):
 * - add or correct the order's ABHA — PATCH /orders/{id}/abha, Idempotency-Key per intent (backend/app/abdm/router_verify.py);
 * - confirm it with ABDM's code — POST …/abha/verify/start {method} then …/confirm {attempt_id, otp, ask_patient}.
 *   The clinic never answers the ABHA question for the patient: no `agree` is ever sent (review round 3, S-2).
 * No route says ahead whether ABDM is on: a 409 ABDM_OFF hides the confirmation for the rest of the visit.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { CO } from '../../text/clinicOrder';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useIntentKey } from '../../ui/intent';
import { asApiError, useWrite } from '../../ui/useWrite';
import type { ApiError } from '../../api/errors';

const A = CO.abha;
const OUR_WORDS: Record<string, string> = {
  ABHA_PERSON_MISMATCH: A.personMismatch, ABHA_OTP_WRONG: A.codeWrong, ABHA_ATTEMPT_USED: A.codeWrong,
  ABHA_ATTEMPT_EXPIRED: A.codeWrong, ATTEMPT_NOT_FOUND: A.codeWrong, TOO_MANY_ABHA_CODES: A.tooManyCodes,
  ABHA_DIFFERS: A.differs, ABHA_LOCKED: A.locked, ABHA_NOT_ON_ORDER: A.notOnOrder, ABHA_CHANGED: A.changedMeanwhile,
};

function said(e: unknown): string | ApiError {
  const err = asApiError(e);
  return OUR_WORDS[err.code] ?? err;
}

function Problem({ problem }: { problem: string | ApiError | null }) {
  if (problem === null) return null;
  if (typeof problem !== 'string') return <ErrorNotice error={problem} />;
  return <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{problem}</p></div>;
}

function Correct({ orderId, onSaved }: { orderId: string; onSaved: () => void }) {
  const [number, setNumber] = useState('');
  const [address, setAddress] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | ApiError | null>(null);
  const [saved, setSaved] = useState(false);
  // UX2-18: the number is read back in groups before anything is sent.
  const [asking, setAsking] = useState(false);
  const intent = useIntentKey();
  const write = useWrite();
  const n = number.trim();
  const a = address.trim();
  const digits = n.replace(/[\s-]/g, '');
  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved(false);
    setProblem(null);
    if (!n && !a) { setError(A.needOne); return; }
    if (n && !/^\d{14}$/.test(digits)) { setError(A.numberShape); return; }
    setError(null);
    setAsking(true);
  }
  function save() {
    const body = { ...(n ? { abha_number: n } : {}), ...(a ? { abha_address: a } : {}) };
    void write.run(async () => {
      try {
        await intent.run(body, (idempotencyKey) => api('PATCH', apiPath`/api/v1/orders/${orderId}/abha`, { body, idempotencyKey }));
      } catch (err) {
        setAsking(false);
        setProblem(said(err));
        return;
      }
      setAsking(false);
      setNumber('');
      setAddress('');
      setSaved(true);
      onSaved();
    });
  }
  const grouped = `${digits.slice(0, 2)}-${digits.slice(2, 6)}-${digits.slice(6, 10)}-${digits.slice(10)}`;
  return (
    <>
    <ConfirmDialog open={asking} title={A.readBackTitle} confirmLabel={A.readBackConfirm} busy={write.busy}
      onConfirm={save} onCancel={() => setAsking(false)}>
      {n ? <p><strong className="mono">{A.readBackNumber(grouped)}</strong></p> : null}
      {a ? <p><strong className="mono">{A.readBackAddress(a)}</strong></p> : null}
      <p className="hint">{A.readBackHint}</p>
    </ConfirmDialog>
    <form noValidate onSubmit={submit} onKeyDown={noImplicitSubmit} aria-label={A.correctTitle}>
      <h3>{A.correctTitle}</h3>
      <p className="hint">{A.correctHint}</p>
      <Field label={A.number} error={error}>
        {(p) => <input {...p} inputMode="numeric" maxLength={20} value={number} onChange={(e) => setNumber(e.target.value)} />}
      </Field>
      <Field label={A.address}>
        {(p) => <input {...p} maxLength={64} value={address} onChange={(e) => setAddress(e.target.value)} />}
      </Field>
      <Problem problem={problem} />
      {saved ? <p role="status" className="notice tone-ok"><Icon name="check" /> {A.saved}</p> : null}
      <button type="submit" disabled={write.busy}>{A.save}</button>
    </form>
    </>
  );
}

function Verify({ orderId, method, onDone, onOff }: {
  orderId: string; method: 'ABHA_NUMBER' | 'ABHA_ADDRESS'; onDone: (out: Schemas['VerifyOut']) => void; onOff: () => void;
}) {
  const [attempt, setAttempt] = useState<Schemas['VerifyStartOut'] | null>(null);
  const [code, setCode] = useState('');
  const [askPatient, setAskPatient] = useState(false);
  const [codeError, setCodeError] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | ApiError | null>(null);
  const write = useWrite();
  function start() {
    setProblem(null);
    void write.run(async () => {
      try {
        setAttempt(await api<Schemas['VerifyStartOut']>('POST', apiPath`/api/v1/orders/${orderId}/abha/verify/start`,
          { body: { method } }));
      } catch (err) {
        if (asApiError(err).code === 'ABDM_OFF') { onOff(); return; }
        setProblem(said(err));
      }
    });
  }
  function confirm(e: FormEvent) {
    e.preventDefault();
    const otp = code.replace(/\D/g, '');
    if (otp.length !== 6) { setCodeError(A.codeShape); return; }
    setCodeError(null);
    setProblem(null);
    if (!attempt) return;
    // Never `agree`: only the patient answers whether results go to their ABHA record (S-2).
    const body = { attempt_id: attempt.attempt_id, otp, ask_patient: askPatient };
    void write.run(async () => {
      let out: Schemas['VerifyOut'];
      try {
        out = await api<Schemas['VerifyOut']>('POST', apiPath`/api/v1/orders/${orderId}/abha/verify/confirm`, { body });
      } catch (err) {
        if (asApiError(err).code === 'ABDM_OFF') { onOff(); return; }
        setProblem(said(err));
        return;
      }
      onDone(out);
    });
  }
  return (
    <section aria-labelledby="abha-verify">
      <h3 id="abha-verify">{A.verifyTitle}</h3>
      <p className="hint">{A.verifyExplain}</p>
      {!attempt ? <button type="button" disabled={write.busy} onClick={start}>{A.askCode}</button> : (
        <form noValidate onSubmit={confirm} onKeyDown={noImplicitSubmit}>
          <p role="status">{A.codeSentTo(attempt.sent_to)}</p>
          <Field label={A.code} required error={codeError}>
            {(p) => <input {...p} inputMode="numeric" autoComplete="one-time-code" value={code}
              onChange={(e) => setCode(e.target.value)} />}
          </Field>
          <label className="block">
            <input type="checkbox" checked={askPatient} onChange={(e) => setAskPatient(e.target.checked)} /> {A.askPatient}
          </label>
          <button type="submit" className="primary" disabled={write.busy}>{A.confirm}</button>
        </form>
      )}
      <Problem problem={problem} />
    </section>
  );
}

export function AbhaPanel({ orderId, mayAct }: { orderId: string; mayAct: boolean }) {
  const view = useApi<Schemas['AbhaOut']>((signal) => api('GET', apiPath`/api/v1/orders/${orderId}/abha`, { signal }),
    [orderId], { isEmpty: () => false });
  const [off, setOff] = useState(false);
  const [done, setDone] = useState<Schemas['VerifyOut'] | null>(null);
  return (
    <section aria-labelledby="abha-title" data-testid="abha-panel">
      <h2 id="abha-title">{A.title}</h2>
      <p className="hint">{A.explain}</p>
      {done ? (
        <div role="status" className="notice tone-ok">
          <Icon name="check" />
          <p>{A.confirmed}{done.patient_asked === true ? ` ${A.patientAsked}` : done.patient_asked === false ? ` ${A.patientNotAsked}` : ''}</p>
        </div>
      ) : null}
      <StateView result={view}>
        {(v) => {
          const binding = v.abha_binding ?? 'NOT_CONFIRMED';
          const method = v.abha_mask ? 'ABHA_NUMBER' : v.abha_address_mask ? 'ABHA_ADDRESS' : null;
          return (
            <>
              <dl className="facts">
                <dt>{A.mask}</dt><dd className="mono">{v.abha_mask ?? A.none}</dd>
                <dt>{A.addressMask}</dt><dd className="mono">{v.abha_address_mask ?? A.none}</dd>
                <dt>{A.binding}</dt><dd>{A.bindings[binding] ?? binding}</dd>
                <dt>{A.answered}</dt><dd>{v.patient_answered ? A.answeredYes : A.answeredNo}</dd>
              </dl>
              <p>{v.message}</p>
              {mayAct && binding !== 'LINKED' ? <Correct orderId={orderId} onSaved={view.reload} /> : null}
              {off ? <p className="notice tone-info"><Icon name="info" /> {A.off}</p>
                : mayAct && binding === 'NOT_CONFIRMED' && method && !done
                  ? <Verify key={`${v.abha_mask ?? ''}-${v.abha_address_mask ?? ''}`} orderId={orderId} method={method}
                    onDone={(out) => { setDone(out); view.reload(); }} onOff={() => setOff(true)} /> : null}
            </>
          );
        }}
      </StateView>
    </section>
  );
}
