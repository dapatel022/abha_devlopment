/**
 * The counter code (`/lab/counter`; plan WEB A15): a patient who chose "decide at the lab" shows a code ABCD-EFGH (any
 * case, with or without the dash — normalised like backend/app/orders/patients.py normalise_code). POST
 * /api/v1/lab/order-codes/otp {code} texts the patient a code naming this lab; POST …/redeem {code, challenge_id, otp}
 * sends the order to this lab and opens it. Every failed redemption gets ONE sentence (the server answers 401
 * CODE_NOT_REDEEMED for every cause — no oracle); that 401 is the code's refusal, never a sign-out.
 */
import { useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router';
import { api } from '../../api/client';
import type { Schemas } from '../../api/types';
import { normaliseOrderCode } from '../../format/codes';
import { LT } from '../../text/lab';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { asApiError, useWrite } from '../../ui/useWrite';
import { kindOf, type ApiError } from '../../api/errors';

const C = LT.counter;
const OUR_WORDS: Record<string, string> = {
  CODE_NOT_REDEEMED: C.failed, ORDER_CODE_NOT_FOUND: C.notFound, TOO_MANY_CODE_ATTEMPTS: C.tooMany,
};

export default function Counter({ title }: { title: string }) {
  const navigate = useNavigate();
  const [code, setCode] = useState('');
  const [codeError, setCodeError] = useState<string | null>(null);
  const [sent, setSent] = useState<(Schemas['CodeOtpSent'] & { code: string }) | null>(null);
  const [otp, setOtp] = useState('');
  const [otpError, setOtpError] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | ApiError | null>(null);
  const [unknown, setUnknown] = useState(false);
  const write = useWrite();

  function said(e: unknown): string | ApiError {
    const err = asApiError(e);
    return OUR_WORDS[err.code] ?? err;
  }

  function ask(e: FormEvent) {
    e.preventDefault();
    setProblem(null);
    const normal = normaliseOrderCode(code);
    if (!normal) { setCodeError(C.codeShape); return; }
    setCodeError(null);
    void write.run(async () => {
      try {
        const out = await api<Schemas['CodeOtpSent']>('POST', '/api/v1/lab/order-codes/otp', { body: { code: normal } });
        setSent({ ...out, code: normal });
      } catch (err) { setProblem(said(err)); }
    });
  }

  function redeem(e: FormEvent) {
    e.preventDefault();
    if (!sent) return;
    setProblem(null);
    setUnknown(false);
    const digits = otp.replace(/\D/g, '');
    if (digits.length !== 6) { setOtpError(C.otpShape); return; }
    setOtpError(null);
    void write.run(async () => {
      try {
        const order = await api<Schemas['LabOrderOut']>('POST', '/api/v1/lab/order-codes/redeem',
          { body: { code: sent.code, challenge_id: sent.challenge_id, otp: digits } });
        navigate(`/lab/orders/${order.id}`);
      } catch (err) {
        // API2-16: no answer (network, time-out, 5xx) is not a refusal — the order may be at this lab already.
        const kind = kindOf(asApiError(err));
        if (kind === 'network' || kind === 'server') { setUnknown(true); return; }
        setProblem(said(err));
      }
    });
  }

  return (
    <PageFrame title={title}>
      <p>{C.explain}</p>
      {!sent ? (
        // implicit-submit: allowed — one code field; Enter asks for the patient's confirmation code (nothing is written)
        <form noValidate onSubmit={ask}>
          <Field label={C.code} hint={C.codeHint} required error={codeError}>
            {(p) => <input {...p} className="mono" autoCapitalize="characters" autoComplete="off" value={code}
              onChange={(e) => setCode(e.target.value)} />}
          </Field>
          <button type="submit" className="primary" disabled={write.busy}>{C.send}</button>
        </form>
      ) : (
        // implicit-submit: allowed — one 6-digit code field; Enter is the expected way to type a code in
        <form noValidate onSubmit={redeem}>
          <p role="status" className="notice tone-info"><Icon name="send" /> {C.sentTo(sent.phone_mask, Math.round(sent.expires_in_seconds / 60))}</p>
          <Field label={C.otp} required error={otpError}>
            {(p) => <input {...p} inputMode="numeric" autoComplete="one-time-code" value={otp} onChange={(e) => setOtp(e.target.value)} />}
          </Field>
          <button type="submit" className="primary" disabled={write.busy}>{C.redeem}</button>{' '}
          <button type="button" onClick={() => { setSent(null); setOtp(''); setCode(''); setProblem(null); }}>{C.startAgain}</button>
        </form>
      )}
      {unknown ? (
        <div role="alert" className="notice tone-warning"><Icon name="alert" />
          <p>{C.unknownOutcome} <Link to="/lab/orders">{C.openOrders}</Link></p></div>
      ) : null}
      {typeof problem === 'string'
        ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{problem}</p></div>
        : <ErrorNotice error={problem} />}
    </PageFrame>
  );
}
