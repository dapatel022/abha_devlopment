/**
 * MEMBER_JOIN for software (an EHR/EMR or a family app): name, kind, its HTTPS webhook and, optionally, its ABDM client
 * id (backend/app/joining/schemas.py:AppJoin). The API refuses internal addresses; this form only insists on https://.
 */
import { useState, type FormEvent } from 'react';
import type { Schemas } from '../../api/types';
import { TEXT } from '../../text/en';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field, useDirtyGuard } from '../../ui/Field';
import type { FormProps } from './Join';
import { noImplicitSubmit } from '../../ui/form';

type AppKind = Schemas['AppKind'];
const KINDS = Object.entries(TEXT.join.appKinds) as Array<[AppKind, string]>;
const E = TEXT.join.errors;

export function JoinAppForm({ peek, busy, error, submit }: FormProps) {
  const [legalName, setLegalName] = useState(peek.legal_name);
  const [kind, setKind] = useState<AppKind | ''>('');
  const [webhook, setWebhook] = useState('');
  const [abdm, setAbdm] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [dirty, setDirty] = useState(false);
  const guard = useDirtyGuard(dirty && !busy);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (legalName.trim().length < 2) found.legalName = E.legalName;
    if (!kind) found.kind = E.appKind;
    if (!/^https:\/\/[^\s/]+/i.test(webhook.trim())) found.webhook = E.webhook;
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setDirty(false);
    submit({ kind: 'APP', legal_name: legalName.trim(), app_kind: kind, webhook_url: webhook.trim(),
      ...(abdm.trim() ? { abdm_client_id: abdm.trim() } : {}) });
  }

  return (
    <form noValidate onSubmit={onSubmit} onChange={() => setDirty(true)} onKeyDown={noImplicitSubmit}>
      <Field label={TEXT.join.legalName} hint={TEXT.join.legalNameHint} required error={errors.legalName}>
        {(p) => <input {...p} value={legalName} onChange={(e) => setLegalName(e.target.value)} />}
      </Field>
      <Field label={TEXT.join.appKind} required error={errors.kind}>
        {(p) => (
          <select {...p} value={kind} onChange={(e) => setKind(e.target.value as AppKind | '')}>
            <option value="">{TEXT.join.choose}</option>
            {KINDS.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
          </select>
        )}
      </Field>
      <Field label={TEXT.join.webhook} hint={TEXT.join.webhookHint} required error={errors.webhook}>
        {(p) => <input {...p} type="url" inputMode="url" value={webhook} onChange={(e) => setWebhook(e.target.value)} />}
      </Field>
      <Field label={TEXT.join.abdmClientId}>
        {(p) => <input {...p} value={abdm} onChange={(e) => setAbdm(e.target.value)} />}
      </Field>
      <ErrorNotice error={error} />
      <button type="submit" className="primary" disabled={busy}>{busy ? TEXT.join.sending : TEXT.join.send}</button>
      {guard}
    </form>
  );
}
