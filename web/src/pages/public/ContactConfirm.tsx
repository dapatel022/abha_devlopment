import { TEXT } from '../../text/en';
import { ErrorNotice } from '../../ui/ErrorNotice';
import type { FormProps } from './Join';

/** CONTACT_CHANGE: the new contact confirms itself (`{"confirm": true}`, backend/app/joining/schemas.py). */
export function ContactConfirm({ peek, busy, error, submit }: FormProps) {
  return (
    <>
      <p>{TEXT.join.contactIntro(peek.legal_name)}</p>
      <ErrorNotice error={error} />
      <button type="button" className="primary" disabled={busy} onClick={() => submit({ confirm: true })}>
        {TEXT.join.contactConfirm}
      </button>
    </>
  );
}
