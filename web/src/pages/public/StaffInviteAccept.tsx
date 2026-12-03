import { TEXT } from '../../text/en';
import { ErrorNotice } from '../../ui/ErrorNotice';
import type { FormProps } from './Join';

/** STAFF_JOIN: one press accepts the role (`{"accept": true}`, backend/app/joining/schemas.py:StaffAccept). */
export function StaffInviteAccept({ peek, busy, error, submit, roleText }: FormProps & { roleText: string }) {
  return (
    <>
      <p>{TEXT.join.staffIntro(peek.legal_name, roleText)}</p>
      <ErrorNotice error={error} />
      <button type="button" className="primary" disabled={busy} onClick={() => submit({ accept: true })}>
        {TEXT.join.staffAccept}
      </button>
    </>
  );
}
