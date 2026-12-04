import { useState, type FormEvent } from 'react';
import { Link, useLocation } from 'react-router';
import { api } from '../api/client';
import { apiPath } from '../api/path';
import { ApiError, kindOf } from '../api/errors';
import type { Schemas } from '../api/types';
import { asRole, homeFor } from '../auth/roles';
import { useSession, type Membership } from '../auth/SessionProvider';
import { ROLE_TEXT } from '../text/roles';
import { TEXT } from '../text/en';
import { usePageTitle } from '../ui/usePageTitle';
import { Field } from '../ui/Field';
import { PersonName } from '../ui/PersonName';

function roleWords(m: Membership): string {
  const role = asRole(m.role);
  return role ? ROLE_TEXT[role] : m.role;
}

function messageFor(e: unknown): string {
  if (!(e instanceof ApiError)) return TEXT.state.server;
  const kind = kindOf(e);
  if (kind === 'rate') return TEXT.signIn.rateLimited;
  if (kind === 'network' || kind === 'server') return TEXT.state[kind];
  return e.message;
}

function PendingMembership({ m }: { m: Membership }) {
  const { refreshMe } = useSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const decide = async (accept: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await api('POST', apiPath`/api/v1/auth/pending-memberships/${m.id}/${accept ? 'accept' : 'decline'}`);
      await refreshMe();
    } catch (e) {
      setError(messageFor(e));
      setBusy(false);
    }
  };
  return (
    <li>
      <span dir="auto">{m.legal_name ?? TEXT.shell.networkOperator}</span> <span className="muted">— {roleWords(m)}</span>
      <div className="actions">
        <button type="button" className="primary" disabled={busy} onClick={() => { void decide(true); }}>
          {TEXT.account.accept}</button>
        <button type="button" disabled={busy} onClick={() => { void decide(false); }}>{TEXT.account.decline}</button>
      </div>
      {error ? <p role="alert" className="field-error">{error}</p> : null}
    </li>
  );
}

function EmailConfirmation() {
  const [email, setEmail] = useState('');
  const [challengeId, setChallengeId] = useState<string | null>(null);
  const [code, setCode] = useState('');
  const [confirmed, setConfirmed] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const request = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) { setError(TEXT.signIn.emailInvalid); return; }
    setBusy(true);
    try {
      const answer = await api<Schemas['OtpRequested']>('POST', '/api/v1/auth/email/confirmation-request',
        { body: { email: email.trim() } });
      setChallengeId(answer.challenge_id);
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  };
  const confirm = async (e: FormEvent) => {
    e.preventDefault();
    if (!challengeId) return;
    setError(null);
    if (!/^\d{6}$/.test(code)) { setError(TEXT.signIn.codeInvalid); return; }
    setBusy(true);
    try {
      const answer = await api<Schemas['EmailConfirmed']>('POST', '/api/v1/auth/email/confirm',
        { body: { challenge_id: challengeId, code } });
      setConfirmed(answer.email_mask);
      setEmail('');
      setCode('');
      setChallengeId(null);
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="email-title">
      <h2 id="email-title">{TEXT.account.emailTitle}</h2>
      <p className="muted">{TEXT.account.emailExplain}</p>
      {confirmed ? <p role="status" className="notice tone-ok">{TEXT.account.emailConfirmed(confirmed)}</p> : null}
      {challengeId === null ? (
        // implicit-submit: allowed — one email field; Enter asks for a confirmation code
        <form onSubmit={request} noValidate>
          <Field label={TEXT.signIn.emailLabel} error={error} required>
            {(p) => <input {...p} type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />}
          </Field>
          <button type="submit" disabled={busy}>{TEXT.account.sendEmailCode}</button>
        </form>
      ) : (
        // implicit-submit: allowed — one code field; Enter confirms the person's own email
        <form onSubmit={confirm} noValidate>
          <p>{TEXT.signIn.codeSentEmail}</p>
          <Field label={TEXT.signIn.codeLabel} error={error} required>
            {(p) => <input {...p} inputMode="numeric" autoComplete="one-time-code" maxLength={6} className="mono"
              value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} />}
          </Field>
          <button type="submit" className="primary" disabled={busy}>{TEXT.account.confirmEmail}</button>
        </form>
      )}
    </section>
  );
}

/** The person's own account: who they are, their memberships, memberships waiting for their answer, their email. */
export default function Account() {
  const { me, role, signOut } = useSession();
  const location = useLocation();
  const notAccepted = (location.state as { reason?: string } | null)?.reason === 'not_accepted';
  usePageTitle(TEXT.account.title);
  if (!me) return null;
  return (
    <>
      <h1>{TEXT.account.title}</h1>
      {notAccepted ? <p role="alert" className="notice tone-warning">{TEXT.account.notAccepted}</p> : null}
      <p><strong><PersonName name={me.user.full_name} /></strong> <span className="mono">{me.user.phone_mask}</span></p>
      {role ? <p><Link to={homeFor(role)}>{TEXT.account.backToWork}</Link></p> : null}

      <section aria-labelledby="memberships-title">
        <h2 id="memberships-title">{TEXT.account.memberships}</h2>
        {me.memberships.length === 0 ? <p>{TEXT.account.noMemberships}</p> : (
          <ul className="plain-list">
            {me.memberships.map((m) => (
              <li key={m.id}><span dir="auto">{m.legal_name ?? TEXT.shell.networkOperator}</span> <span className="muted">— {roleWords(m)}</span></li>
            ))}
          </ul>
        )}
        {me.memberships.length > 1 ? <p><Link to="/choose">{TEXT.account.switch}</Link></p> : null}
      </section>

      {me.pending_memberships.length > 0 ? (
        <section aria-labelledby="pending-title">
          <h2 id="pending-title">{TEXT.account.pending}</h2>
          <p className="muted">{TEXT.account.pendingExplain}</p>
          <ul className="plain-list">{me.pending_memberships.map((m) => <PendingMembership key={m.id} m={m} />)}</ul>
        </section>
      ) : null}

      <EmailConfirmation />
      <p><button type="button" onClick={() => { void signOut(); }}>{TEXT.shell.signOut}</button></p>
    </>
  );
}
