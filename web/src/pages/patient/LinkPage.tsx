/**
 * The link and code steps of the patient's door (plan WEB A20). Opening the link shows ONLY where the code will go
 * (`phone_mask`); nothing about the order before the code. The code step survives a reload (the phone may discard
 * the tab while the patient reads the SMS): the challenge id and send time are kept with the link in this tab.
 * "Send a new code" waits 60 s after a code was sent, so a nervous double tap never burns the phone's code allowance.
 * A link that no longer opens offers "Text me a new link" and the find page (plan WEB C1).
 */
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { api } from '../../api/client';
import type { Schemas } from '../../api/types';
import { linkStore } from '../../patient/linkTokens';
import { usePatient } from '../../patient/PatientProvider';
import { TEXT } from '../../text/en';
import { PT } from '../../text/patient';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { useWrite } from '../../ui/useWrite';
import { RenewLink } from './NewLink';

const RESEND_AFTER_S = 60;

function Message({ title, body, tone = 'info' }: { title: string; body: string; tone?: 'info' | 'warning' }) {
  return (
    <>
      <h1 id="page-title">{title}</h1>
      <div className={`notice tone-${tone}`}><Icon name={tone === 'warning' ? 'alert' : 'info'} /><p>{body}</p></div>
    </>
  );
}

function useNow(enabled: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!enabled) return undefined;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [enabled]);
  return now;
}

function CodeStep({ phoneMask }: { phoneMask: string | null }) {
  const { signedIn, recheck, takeSendRequest } = usePatient();
  const [sent, setSent] = useState(() => {
    const l = linkStore.read();
    const live = l?.challengeId && l.codeSentAt && Date.now() < l.codeSentAt + (l.codeExpiresInSeconds ?? 300) * 1000;
    return live && l.challengeId && l.codeSentAt
      ? { id: l.challengeId, at: l.codeSentAt, life: l.codeExpiresInSeconds ?? 300 } : null;
  });
  const codeRef = useRef<HTMLInputElement>(null);
  const [code, setCode] = useState('');
  const [codeError, setCodeError] = useState<string | null>(null);
  const write = useWrite();
  const now = useNow(sent !== null);
  // `now` may be a tick older than the send: never count more than the full wait.
  const waitS = sent ? Math.max(0, RESEND_AFTER_S - Math.floor(Math.max(0, now - sent.at) / 1000)) : 0;
  const mask = phoneMask ?? '';

  function failed(status: number) {
    // The link itself stopped working meanwhile (replaced, expired, order cancelled): look at it again.
    if (status === 404 || status === 410) recheck();
  }

  // The code field appears after "Send me the code": focus goes to it, so a screen reader says it is there (UX-15).
  useEffect(() => { if (sent) codeRef.current?.focus(); }, [sent]);

  function sendCode() {
    const link = linkStore.read();
    if (!link) { recheck(); return; }
    void write.run(async () => {
      try {
        const out = await api<Schemas['CodeSent']>('POST', '/api/v1/patient-links/otp',
          { auth: 'none', body: { token: link.token } });
        const at = Date.now();
        linkStore.save({ ...link, lastActivityAt: at, challengeId: out.challenge_id, codeSentAt: at,
          codeExpiresInSeconds: out.expires_in_seconds });
        setSent({ id: out.challenge_id, at, life: out.expires_in_seconds });
        setCode('');
      } catch (e) {
        failed((e as { status?: number }).status ?? 0);
        throw e;
      }
    });
  }

  function verify(e: FormEvent) {
    e.preventDefault();
    const link = linkStore.read();
    if (!link || !sent) { recheck(); return; }
    if (!/^\d{6}$/.test(code.trim())) { setCodeError(PT.codeInvalid); return; }
    setCodeError(null);
    void write.run(async () => {
      try {
        const out = await api<Schemas['PatientSessionOut']>('POST', '/api/v1/patient-links/verify',
          { auth: 'none', body: { token: link.token, challenge_id: sent.id, code: code.trim() } });
        signedIn(out);
      } catch (err) {
        failed((err as { status?: number }).status ?? 0);
        throw err;
      }
    });
  }

  // "Send me the code" pressed on "Your visit has ended": the code goes as soon as the link is found good (UX-20).
  useEffect(() => {
    if (!sent && takeSendRequest()) sendCode();
    // Once, when the code step opens.
  }, []);

  const rate = write.error?.status === 429;
  return (
    <>
      {!sent ? (
        <>
          <p>{PT.codeIntro(mask)}</p>
          <button type="button" className="primary" disabled={write.busy} onClick={sendCode}>{PT.sendCode}</button>
        </>
      ) : (
        // implicit-submit: allowed — one code field; Enter opens the order, nothing is written
        <form onSubmit={verify} noValidate>
          <p role="status">{PT.codeSent(mask, Math.max(1, Math.round(sent.life / 60)))}</p>
          <Field label={PT.codeLabel} required error={codeError}>
            {/* Digits only, so a pasted "123 456" keeps its six digits (UX-19). */}
            {(p) => <input {...p} ref={codeRef} value={code} inputMode="numeric" autoComplete="one-time-code"
              onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))} />}
          </Field>
          <button type="submit" className="primary" disabled={write.busy}>{PT.open}</button>
          <p className="hint">{waitS > 0 ? PT.resendIn(waitS) : null}</p>
          <button type="button" disabled={write.busy || waitS > 0} onClick={sendCode}>{PT.resend}</button>
        </form>
      )}
      {rate ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{PT.tooMany}</p></div>
        : <ErrorNotice error={write.error} />}
    </>
  );
}

/** "Lost the text?" — the find page (`/o/new`, plan WEB C1), which needs no link. */
function FindLinkPointer() {
  return <p><Link to="/o/new">{PT.findLink}</Link></p>;
}

export function LinkPage() {
  const { stage, phoneMask, checkError, recheck, renewToken } = usePatient();
  return (
    <section aria-labelledby="page-title" className="patient-page">
      {stage === 'no_link' ? <><Message title={PT.noLinkTitle} body={PT.noLinkBody} /><FindLinkPointer /></> : null}
      {stage === 'not_found' ? (
        <>
          <Message title={PT.notFoundTitle} body={PT.notFoundBody} tone="warning" />
          {/* A replaced link — or a visit it ended — looks the same as an expired one to the page (C1 ruling). */}
          <p><strong>{PT.notFoundNewer}</strong></p>
          {renewToken ? <RenewLink token={renewToken} /> : null}
          <FindLinkPointer />
        </>
      ) : null}
      {stage === 'cancelled' ? <Message title={PT.cancelledTitle} body={PT.cancelledBody} /> : null}
      {stage === 'checking' ? (
        <>
          <h1 id="page-title">{PT.title}</h1>
          {checkError ? (
            <div role="alert" className="notice tone-warning">
              <Icon name="alert" /><p>{checkError.status === 0 ? TEXT.state.network : TEXT.state.server}</p>
              <button type="button" onClick={() => recheck()}>{TEXT.state.retry}</button>
            </div>
          ) : <p role="status" className="muted">{PT.checking}</p>}
        </>
      ) : null}
      {stage === 'code' ? (<><h1 id="page-title">{PT.title}</h1><CodeStep phoneMask={phoneMask} /></>) : null}
      {stage === 'ended' ? (
        <>
          <Message title={PT.endedTitle} body={PT.endedBody} />
          <button type="button" className="primary" onClick={() => recheck({ thenSend: true })}>{PT.sendCode}</button>
        </>
      ) : null}
    </section>
  );
}
