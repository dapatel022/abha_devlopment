import { useState, type FormEvent } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { api } from '../api/client';
import { ApiError, kindOf } from '../api/errors';
import type { Schemas } from '../api/types';
import { safeNext } from '../auth/next';
import { asRole, homeFor } from '../auth/roles';
import { useSession, type SignedIn } from '../auth/SessionProvider';
import { TEXT } from '../text/en';
import { Field } from '../ui/Field';

type Requested = Schemas['OtpRequested'];

/** "9876543210", "+91 98765 43210", "098765 43210" → the 10 digits of an Indian mobile number, else null. */
export function indianMobile(typed: string): string | null {
  let digits = typed.replace(/[\s-]/g, '');
  if (digits.startsWith('+91')) digits = digits.slice(3);
  else if (digits.length === 12 && digits.startsWith('91')) digits = digits.slice(2);
  else if (digits.length === 11 && digits.startsWith('0')) digits = digits.slice(1);
  return /^[6-9]\d{9}$/.test(digits) ? digits : null;
}

function messageFor(e: unknown): string {
  if (!(e instanceof ApiError)) return TEXT.state.server;
  const kind = kindOf(e);
  if (kind === 'rate') return TEXT.signIn.rateLimited;
  if (kind === 'network' || kind === 'server') return TEXT.state[kind];
  return e.message;
}

export default function SignIn() {
  const { signIn } = useSession();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const next = safeNext(params.get('next'));
  const [mode, setMode] = useState<'phone' | 'email'>('phone');
  const [contact, setContact] = useState('');
  const [challengeId, setChallengeId] = useState<string | null>(null);
  const [code, setCode] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function requestCode(e: FormEvent) {
    e.preventDefault();
    setError(null);
    let body: { phone: string } | { email: string };
    if (mode === 'phone') {
      const phone = indianMobile(contact);
      if (!phone) { setError(TEXT.signIn.phoneInvalid); return; }
      body = { phone };
    } else {
      const email = contact.trim();
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { setError(TEXT.signIn.emailInvalid); return; }
      body = { email };
    }
    setBusy(true);
    try {
      const answer = await api<Requested>('POST', '/api/v1/auth/otp/request', { auth: 'none', body });
      setChallengeId(answer.challenge_id);
      setCode('');
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  }

  async function verify(e: FormEvent) {
    e.preventDefault();
    if (!challengeId) return;
    setError(null);
    if (!/^\d{6}$/.test(code)) { setError(TEXT.signIn.codeInvalid); return; }
    setBusy(true);
    try {
      const answer = await api<SignedIn>('POST', '/api/v1/auth/otp/verify', { auth: 'none',
        body: { challenge_id: challengeId, code } });
      signIn(answer);
      const only = answer.memberships.length === 1 ? asRole(answer.memberships[0]!.role) : null;
      if (only) navigate(next !== '/' ? next : homeFor(only), { replace: true });
      else if (answer.memberships.length > 1) navigate(`/choose?next=${encodeURIComponent(next)}`, { replace: true });
      else navigate('/account', { replace: true });
    } catch (err) {
      setError(messageFor(err));
      setBusy(false);
    }
  }

  const switchMode = () => {
    setMode(mode === 'phone' ? 'email' : 'phone');
    setContact('');
    setError(null);
  };

  return (
    <>
      <a className="skip-link" href="#main">{TEXT.shell.skip}</a>
      <header className="app-header"><span className="app-name">{TEXT.appName}</span></header>
      <main id="main" tabIndex={-1} className="narrow">
        <h1>{TEXT.signIn.title}</h1>
        {challengeId === null ? (
          <form onSubmit={requestCode} noValidate>
            {mode === 'phone' ? (
              <Field label={TEXT.signIn.phoneLabel} hint={TEXT.signIn.phoneHint} error={error} required>
                {(p) => <input {...p} type="tel" inputMode="tel" autoComplete="tel-national" value={contact}
                  onChange={(e) => setContact(e.target.value)} />}
              </Field>
            ) : (
              <Field label={TEXT.signIn.emailLabel} hint={TEXT.signIn.emailHint} error={error} required>
                {(p) => <input {...p} type="email" autoComplete="email" value={contact}
                  onChange={(e) => setContact(e.target.value)} />}
              </Field>
            )}
            <div className="actions">
              <button type="submit" className="primary" disabled={busy}>{TEXT.signIn.sendCode}</button>
              <button type="button" className="link" onClick={switchMode}>
                {mode === 'phone' ? TEXT.signIn.useEmail : TEXT.signIn.usePhone}
              </button>
            </div>
          </form>
        ) : (
          <form onSubmit={verify} noValidate>
            <p>{mode === 'phone' ? TEXT.signIn.codeSentPhone : TEXT.signIn.codeSentEmail}</p>
            <Field label={TEXT.signIn.codeLabel} error={error} required>
              {(p) => <input {...p} inputMode="numeric" autoComplete="one-time-code" maxLength={6} className="mono"
                value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} />}
            </Field>
            <div className="actions">
              <button type="submit" className="primary" disabled={busy}>{TEXT.signIn.signIn}</button>
              <button type="button" className="link" onClick={() => { setChallengeId(null); setError(null); }}>
                {TEXT.signIn.startAgain}
              </button>
            </div>
          </form>
        )}
      </main>
    </>
  );
}
