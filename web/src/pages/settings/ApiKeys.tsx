/**
 * The member's own API keys (plan WEB A9; backend/app/members/router_self.py): list, create (shown once, an
 * Idempotency-Key per intent), revoke with a confirmation. At most 10 active keys (MAX_ACTIVE_KEYS_PER_MEMBER).
 * Step-up OTP before creating a key is owner decision OD-W7 — not built.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { TEXT } from '../../text/en';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { IndiaTime } from '../../ui/IndiaTime';
import { PageFrame } from '../../ui/PageFrame';
import { ShownOnce } from '../../ui/ShownOnce';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useIntentKey } from '../../ui/intent';
import { useWrite } from '../../ui/useWrite';

type MyKey = Schemas['MyKey'];
type MyKeys = Schemas['MyKeys'];
type ApiKeyIssued = Schemas['ApiKeyIssued'];
const KEY_CAP = 10;
const T = TEXT.settings;

export default function ApiKeys({ title }: { title: string }) {
  const keys = useApi<MyKeys>((signal) => api<MyKeys>('GET', '/api/v1/members/me/api-keys', { signal }), []);
  const [name, setName] = useState('');
  const [nameError, setNameError] = useState<string | null>(null);
  const [issued, setIssued] = useState<ApiKeyIssued | null>(null);
  const [revoking, setRevoking] = useState<MyKey | null>(null);
  const intent = useIntentKey();
  const [lost, setLost] = useState(false);
  const create = useWrite();
  const revoke = useWrite();
  const active = keys.data?.items.filter((k) => !k.revoked_at).length ?? 0;
  const atCap = active >= KEY_CAP || create.error?.code === 'TOO_MANY_KEYS';

  function onCreate(e: FormEvent) {
    e.preventDefault();
    const wanted = name.trim();
    if (!wanted) { setNameError(T.errors.keyName); return; }
    setNameError(null);
    setLost(false);
    // One key per intent: a retry of the same name reuses it, so a lost answer never makes a second key.
    void create.run(async () => {
      try {
        const answer = await intent.run({ name: wanted }, (idempotencyKey) => api<ApiKeyIssued>('POST',
          '/api/v1/members/me/api-keys', { body: { name: wanted }, idempotencyKey }));
        setName('');
        setIssued(answer);
        keys.reload();
      } catch (e) {
        // The key WAS made, but its one-time answer was lost and is never replayed (API-7): say so, show the list (the
        // key nobody holds can be revoked there), and the next press is a new intent (the intent ended on this 409).
        if ((e as { code?: string }).code === 'IDEMPOTENT_REPLAY_HAS_SECRET') {
          setLost(true);
          keys.reload();
          return;
        }
        throw e;
      }
    });
  }

  function onRevoke() {
    const key = revoking;
    if (!key) return;
    void revoke.run(async () => {
      await api('DELETE', apiPath`/api/v1/members/me/api-keys/${key.id}`);
      setRevoking(null);
      // API2-28: a key was freed — an earlier TOO_MANY_KEYS refusal no longer holds.
      if (create.error?.code === 'TOO_MANY_KEYS') create.setError(null);
      keys.reload();
    });
  }

  return (
    <PageFrame title={title}>
      <p>{T.keysExplain}</p>
      {issued ? (
        <ShownOnce title={T.newKeyTitle} value={issued.key} onDone={() => setIssued(null)} />
      ) : null}
      <form noValidate onKeyDown={noImplicitSubmit} onSubmit={onCreate}>
        <Field label={T.keyName} hint={T.keyNameHint} required error={nameError}>
          {(p) => <input {...p} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
        </Field>
        {atCap ? <p className="notice tone-warning" role="status">{T.keyCap}</p> : null}
        {lost ? <div role="alert" className="notice tone-warning"><p>{T.keyLost}</p></div> : null}
        {create.error && create.error.code !== 'TOO_MANY_KEYS' ? <ErrorNotice error={create.error} /> : null}
        <button type="submit" className="primary" disabled={create.busy || atCap}>{T.createKey}</button>
      </form>
      <StateView result={keys} empty={<p>{T.noKeys}</p>}>
        {(data) => (
          <div className="table-wrap"><table>
            <caption className="sr-only">{T.keysTitle}</caption>
            <thead>
              <tr>
                <th scope="col">{T.keyColumns.name}</th><th scope="col">{T.keyColumns.prefix}</th>
                <th scope="col">{T.keyColumns.created}</th><th scope="col">{T.keyColumns.lastUsed}</th>
                <th scope="col">{T.keyColumns.status}</th><th scope="col"><span className="sr-only">{T.revokeConfirm}</span></th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((k) => (
                <tr key={k.id}>
                  <td dir="auto">{k.name}</td>
                  <td><code>{k.key_prefix}</code></td>
                  <td><IndiaTime iso={k.created_at} /></td>
                  <td>{k.last_used_at ? <IndiaTime iso={k.last_used_at} /> : T.never}</td>
                  <td>{k.revoked_at ? T.revoked : T.active}</td>
                  <td>
                    {k.revoked_at ? null : (
                      <button type="button" onClick={() => { revoke.setError(null); setRevoking(k); }}>
                        {T.revoke(k.name)}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </StateView>
      <ConfirmDialog open={revoking !== null} title={T.revokeTitle} confirmLabel={T.revokeConfirm} danger
        busy={revoke.busy} onConfirm={onRevoke} onCancel={() => setRevoking(null)} error={revoke.error}>
        <p><strong dir="auto">{revoking?.name}</strong> <code>{revoking?.key_prefix}</code></p>
        <p>{T.revokeBody}</p>
      </ConfirmDialog>
    </PageFrame>
  );
}
