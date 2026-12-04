/**
 * "Text me a new link" (plan WEB C1; backend B1b/B1c — `backend/app/orders/router_patient.py`, `orders/self_link.py`).
 * - `RenewLink`: from a link that no longer opens — `POST /api/v1/patient-links/renew {token}` (the old token, in the BODY).
 * - `FindLink`: by the order's phone number and its reference — `POST /api/v1/patient-links/find {phone, short_ref}`.
 * Both routes answer `202 {"status": "ACCEPTED"}` whether or not anything was sent, so both show the SAME neutral
 * sentence (`NewLinkSent`): the page never says whether an order, a phone or a link exists. A new link is texted ONLY to
 * the phone the order was made for (the typed number only finds the order), at most 2 a day per order, 10 minutes apart.
 */
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import type { Schemas } from '../../api/types';
import { indianMobile } from '../../format/phone';
import { PT } from '../../text/patient';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { noImplicitSubmit } from '../../ui/form';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { OrderReference } from '../../ui/OrderCode';
import { useWrite } from '../../ui/useWrite';

/** The order reference as the server reads it (`self_link.normalise_short_ref`): separators away, 8 hex digits. */
export function looksLikeReference(typed: string): boolean {
  return /^[0-9a-f]{8}$/i.test(typed.trim().replace(/[\s\-_./:]+/g, ''));
}

/** The one answer to every request for a new link (focused, so a screen reader says it at once). Nothing may be sent
 *  (the order's state, the limits): it says whom to ask when no text comes (Z-9) — the order's own `ask_about_text`
 *  where the page has the order, else a neutral phrase. */
export function NewLinkSent({ askAbout }: { askAbout?: string | undefined }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { ref.current?.focus(); }, []);
  return (
    <div ref={ref} role="status" tabIndex={-1} className="notice tone-ok" data-testid="new-link-sent">
      <Icon name="check" />
      <div><strong>{PT.newLinkSentTitle}</strong><p>{PT.newLinkSentBody}</p>
        <p>{PT.noTextComes(askAbout ?? PT.noTextComesWhom)}</p></div>
    </div>
  );
}

/** From a link that no longer opens: the old token goes to `renew` in the body; it lives only in memory here. */
export function RenewLink({ token }: { token: string }) {
  const [sent, setSent] = useState(false);
  const write = useWrite();
  function renew() {
    void write.run(async () => {
      await api<Schemas['Accepted']>('POST', '/api/v1/patient-links/renew',
        { auth: 'none', body: { token } satisfies Schemas['LinkIn'] });
      setSent(true);
    });
  }
  if (sent) return <NewLinkSent />;
  return (
    <>
      <p>{PT.newLinkExplain}</p>
      <ErrorNotice error={write.error} />
      <button type="button" className="primary" disabled={write.busy} onClick={renew}>{PT.newLinkButton}</button>
    </>
  );
}

/** Phone number + order reference. With `fixedRef` (an order already open on this page) only the phone is asked. */
export function FindLink({ fixedRef, askAbout }: { fixedRef?: string; askAbout?: string }) {
  const [phone, setPhone] = useState('');
  const [ref, setRef] = useState('');
  const [errors, setErrors] = useState<{ phone?: string; ref?: string }>({});
  const [sent, setSent] = useState(false);
  const write = useWrite();
  function submit(e: FormEvent) {
    e.preventDefault();
    const digits = indianMobile(phone);
    const reference = fixedRef ?? ref.trim();
    const found = { ...(digits ? {} : { phone: PT.phoneInvalid }), ...(looksLikeReference(reference) ? {} : { ref: PT.refInvalid }) };
    setErrors(found);
    if (!digits || found.ref) return;
    void write.run(async () => {
      await api<Schemas['Accepted']>('POST', '/api/v1/patient-links/find',
        { auth: 'none', body: { phone: `+91${digits}`, short_ref: reference } satisfies Schemas['FindIn'] });
      setSent(true);
    });
  }
  if (sent) return <NewLinkSent askAbout={askAbout} />;
  return (
    <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
      <Field label={PT.phoneLabel} hint={PT.phoneHint} required error={errors.phone ?? null}>
        {(p) => <input {...p} type="tel" inputMode="tel" autoComplete="tel-national" value={phone}
          onChange={(e) => setPhone(e.target.value)} />}
      </Field>
      {fixedRef ? <p><OrderReference value={fixedRef} /></p> : (
        <Field label={PT.refLabel} hint={PT.refHint} required error={errors.ref ?? null}>
          {(p) => <input {...p} className="mono" autoComplete="off" autoCapitalize="characters" spellCheck={false}
            value={ref} onChange={(e) => setRef(e.target.value)} />}
        </Field>
      )}
      <ErrorNotice error={write.error} />
      <button type="submit" className="primary" disabled={write.busy}>{PT.newLinkButton}</button>
    </form>
  );
}

/** `/o/new` — needs no link and no session. */
export function NewLinkPage() {
  return (
    <section aria-labelledby="page-title" className="patient-page">
      <h1 id="page-title">{PT.newLinkTitle}</h1>
      <p>{PT.newLinkIntro}</p>
      <p className="muted">{PT.newLinkExplain}</p>
      <FindLink />
    </section>
  );
}
