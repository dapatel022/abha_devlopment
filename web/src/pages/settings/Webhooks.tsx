/**
 * Webhooks (plan WEB A9; backend/app/webhooks/router.py): the address on file, the signing secret (made or rotated
 * after a warning that rotation has no overlap — KNOWN-BUGS NB-013 — and shown once), the delivery log with a status
 * filter, and replays of FAILED deliveries (each at most WEBHOOK_MAX_REPLAYS = 3 times).
 */
import { useState } from 'react';
import { api } from '../../api/client';
import { apiPath, withQuery } from '../../api/path';
import type { Schemas } from '../../api/types';
import { TEXT } from '../../text/en';
import { DELIVERY_STATUS_TEXT } from '../../text/statuses';
import { Badge } from '../../ui/Badge';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { IndiaTime } from '../../ui/IndiaTime';
import { PageFrame } from '../../ui/PageFrame';
import { ShownOnce } from '../../ui/ShownOnce';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';

type DeliveryPage = Schemas['DeliveryPage'];
type DeliveryStatus = Schemas['DeliveryStatus'];
type SecretOut = Schemas['SecretOut'];
type Profile = Pick<Schemas['MemberProfileOut'], 'webhook_url' | 'pending_webhook_url'>;
const T = TEXT.settings;

export default function Webhooks({ title }: { title: string }) {
  const profile = useApi<Profile>((signal) => api<Profile>('GET', '/api/v1/members/me', { signal }), [],
    { isEmpty: () => false });
  const [filter, setFilter] = useState<DeliveryStatus | ''>('');
  const deliveries = useApi<DeliveryPage>((signal) => api<DeliveryPage>('GET',
    withQuery('/api/v1/members/me/webhook-deliveries', { status: filter || undefined, limit: 50 }), { signal }), [filter]);
  const [asking, setAsking] = useState(false);
  const [secret, setSecret] = useState<SecretOut | null>(null);
  const [replayed, setReplayed] = useState<number | null>(null);
  const rotate = useWrite();
  const replay = useWrite();

  function makeSecret() {
    void rotate.run(async () => {
      setSecret(await api<SecretOut>('POST', '/api/v1/members/me/webhook-secret'));
      setAsking(false);
    });
  }

  function replayAll() {
    void replay.run(async () => {
      const answer = await api<Schemas['ReplayedOut']>('POST', '/api/v1/members/me/webhook-deliveries/replay-failed');
      setReplayed(answer.replayed);
      deliveries.reload();
    });
  }

  function replayOne(id: string) {
    setReplayed(null);
    void replay.run(async () => {
      await api('POST', apiPath`/api/v1/members/me/webhook-deliveries/${id}/replay`);
      deliveries.reload();
    });
  }

  return (
    <PageFrame title={title}>
      <StateView result={profile}>
        {(p) => (
          <>
            <h2>{T.webhookUrl}</h2>
            <p>{p.webhook_url ? <code>{p.webhook_url}</code> : T.noWebhook}</p>
            {p.pending_webhook_url ? <p className="notice tone-info">{T.pendingWebhook} <code>{p.pending_webhook_url}</code></p> : null}
          </>
        )}
      </StateView>
      {secret ? (
        <ShownOnce title={T.newSecretTitle} value={secret.secret} onDone={() => setSecret(null)}>
          <p>{T.signatureHeader}: <code>{secret.signature_header}</code>. {T.scheme}: <code>{secret.scheme}</code>.</p>
        </ShownOnce>
      ) : null}
      <p><button type="button" onClick={() => { rotate.setError(null); setAsking(true); }}>{T.secretButton}</button></p>
      <ConfirmDialog open={asking} title={T.secretTitle} confirmLabel={T.secretConfirm} busy={rotate.busy}
        onConfirm={makeSecret} onCancel={() => setAsking(false)} error={rotate.error}>
        <p>{T.secretBody}</p>
      </ConfirmDialog>

      <h2>{T.deliveriesTitle}</h2>
      <div className="toolbar">
        <label htmlFor="delivery-filter">{T.deliveriesFilter}</label>
        <select id="delivery-filter" value={filter} onChange={(e) => setFilter(e.target.value as DeliveryStatus | '')}>
          <option value="">{T.all}</option>
          {(Object.keys(DELIVERY_STATUS_TEXT) as DeliveryStatus[]).map((s) => (
            <option key={s} value={s}>{DELIVERY_STATUS_TEXT[s].label}</option>
          ))}
        </select>
        <button type="button" onClick={replayAll} disabled={replay.busy}>{T.replayAll}</button>
      </div>
      <div aria-live="polite">{replayed !== null ? <p>{T.replayed(replayed)}</p> : null}</div>
      {replay.error ? (
        replay.error.code === 'REPLAY_LIMIT'
          ? <p role="alert" className="notice tone-warning">{T.replayLimit}</p>
          : <ErrorNotice error={replay.error} />
      ) : null}
      <StateView result={deliveries} empty={<p>{T.noDeliveries}</p>}>
        {(data) => (
          <div className="table-wrap"><table>
            <caption className="sr-only">{T.deliveriesTitle}</caption>
            <thead>
              <tr>
                <th scope="col">{T.deliveryColumns.event}</th><th scope="col">{T.deliveryColumns.order}</th>
                <th scope="col">{T.deliveryColumns.status}</th><th scope="col">{T.deliveryColumns.attempts}</th>
                <th scope="col">{T.deliveryColumns.answer}</th><th scope="col">{T.deliveryColumns.created}</th>
                <th scope="col">{T.deliveryColumns.replays}</th>
                <th scope="col"><span className="sr-only">{T.replayAll}</span></th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((d) => (
                <tr key={d.id}>
                  <td><code>{d.event_type}</code> #{d.seq}</td>
                  <td><code>{d.order_id.slice(0, 8)}</code></td>
                  <td><Badge text={DELIVERY_STATUS_TEXT[d.status]} /></td>
                  <td>{d.attempts}</td>
                  <td>{d.last_status_code ?? '—'}{d.last_error ? <> <code>{d.last_error}</code></> : null}</td>
                  <td><IndiaTime iso={d.created_at} /></td>
                  <td>{d.replay_count}</td>
                  <td>
                    {d.status === 'FAILED' ? (
                      <button type="button" disabled={replay.busy} onClick={() => replayOne(d.id)}>
                        {T.replayOne(d.seq)}
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </StateView>
    </PageFrame>
  );
}
