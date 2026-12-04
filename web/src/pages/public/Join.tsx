/**
 * An invite link (`/join#<token>`, or the old `/join/<token>` of links already texted; plan WEB A8, B10): peek (does
 * not use the link up), then the form its purpose needs — MEMBER_JOIN by member kind (CLINIC, APP, and
 * LAB — C3), STAFF_JOIN, CONTACT_CHANGE (backend/app/joining/models.py:InvitePurpose) — and one POST that uses it up. The
 * token goes ONLY in POST bodies: `POST /public/invites/peek {token}` and `POST /public/invites/complete {token, data}`
 * (backend/app/joining/router.py, B10) — never in a path, a query or a header.
 */
import { useState } from 'react';
import { Link } from 'react-router';
import { api } from '../../api/client';
import { ApiError, CLIENT_CODES } from '../../api/errors';
import type { Schemas } from '../../api/types';
import { asRole } from '../../auth/roles';
import { TEXT } from '../../text/en';
import { ROLE_TEXT } from '../../text/roles';
import { IndiaTime } from '../../ui/IndiaTime';
import { PersonName } from '../../ui/PersonName';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { ContactConfirm } from './ContactConfirm';
import { JoinAppForm } from './JoinAppForm';
import { JoinClinicForm } from './JoinClinicForm';
import { JoinLabForm } from './JoinLabForm';
import { INVITE_TOKEN_KEY } from './linkAddress';
import { useBfcacheForget, useLinkToken } from './linkToken';
import { LinkDead, PublicFrame } from './PublicFrame';
import { StaffInviteAccept } from './StaffInviteAccept';

export type InvitePeek = Schemas['InvitePeek'];
type InviteCompleted = Schemas['InviteCompleted'];

export interface FormProps {
  peek: InvitePeek;
  busy: boolean;
  error: ApiError | null;
  submit(body: unknown): void;
}

const STORAGE_KEY = INVITE_TOKEN_KEY;

function Done({ done }: { done: InviteCompleted }) {
  return (
    <div role="status" className="notice tone-ok">
      <h2>{TEXT.join.doneTitle}</h2>
      {done.next_step === 'SIGN_IN' ? (
        <><p>{TEXT.join.doneSignIn}</p><p><Link to="/sign-in">{TEXT.join.signIn}</Link></p></>
      ) : null}
      {done.next_step === 'AWAIT_VERIFICATION' ? <p>{TEXT.join.doneAwait}</p> : null}
      {done.next_step === 'NONE' ? <p>{TEXT.join.doneContact}</p> : null}
    </div>
  );
}

function Intro({ peek }: { peek: InvitePeek }) {
  return (
    <p>
      {TEXT.join.intro} <PersonName name={peek.legal_name} />.{' '}
      {TEXT.join.sentTo(peek.destination_mask)} <IndiaTime iso={peek.expires_at} />.
    </p>
  );
}

function FormFor(props: FormProps) {
  const { peek } = props;
  if (peek.purpose === 'STAFF_JOIN') {
    const role = asRole(peek.role);
    return <StaffInviteAccept {...props} roleText={role ? ROLE_TEXT[role] : (peek.role ?? '')} />;
  }
  if (peek.purpose === 'CONTACT_CHANGE') return <ContactConfirm {...props} />;
  if (peek.member_kind === 'CLINIC') return <JoinClinicForm {...props} />;
  if (peek.member_kind === 'APP') return <JoinAppForm {...props} />;
  if (peek.member_kind === 'LAB') return <JoinLabForm {...props} />;
  return <p className="notice tone-info">{TEXT.join.labLater}</p>;
}

export default function Join() {
  const { token, forget } = useLinkToken(STORAGE_KEY, '/join');
  const [done, setDone] = useState<InviteCompleted | null>(null);
  const [dead, setDead] = useState(() => token === null);
  const write = useWrite();
  // SEC2-3 (Z-14): into the back/forward cache → the stored token is forgotten; back from it → the form is closed (the
  // token held in memory is not used again; the person reopens the texted link, which a peek never uses up).
  useBfcacheForget(forget, () => { forget(); setDead(true); });
  const peek = useApi<InvitePeek>(async (signal) => {
    if (!token) throw new ApiError(404, 'INVITE_NOT_FOUND', TEXT.join.deadBody, null);
    try {
      return await api<InvitePeek>('POST', '/api/v1/public/invites/peek',
        { auth: 'none', signal, body: { token } satisfies Schemas['TokenIn'] });
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) { forget(); setDead(true); }
      throw e;
    }
  }, [token]);

  const submit = (body: unknown) => {
    void write.run(async () => {
      try {
        const answer = await api<InviteCompleted>('POST', '/api/v1/public/invites/complete',
          { auth: 'none', body: { token: token ?? '', data: body } satisfies Schemas['InviteCompleteIn'] });
        forget();
        setDone(answer);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404 && e.code !== CLIENT_CODES.noSession) {
          forget();
          setDead(true);
          return;
        }
        throw e;
      }
    });
  };

  let body;
  if (dead) body = <LinkDead />;
  else if (done) body = <Done done={done} />;
  else {
    body = (
      <StateView result={peek}>
        {(p) => (
          <>
            <Intro peek={p} />
            <FormFor peek={p} busy={write.busy} error={write.error} submit={submit} />
          </>
        )}
      </StateView>
    );
  }
  return <PublicFrame title={TEXT.publicPages.join}>{body}</PublicFrame>;
}
