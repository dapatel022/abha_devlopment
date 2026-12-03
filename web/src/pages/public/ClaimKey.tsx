/**
 * A key-claim link (`/claim-key/<token>`, plan WEB A8): peek, then ONE press collects the key, shown once with "store
 * it now" (backend/app/joining/router.py:collect_key). The key lives only in this component's memory: never stored,
 * never logged, gone when the page is left.
 */
import { useState } from 'react';
import { api } from '../../api/client';
import { ApiError } from '../../api/errors';
import type { Schemas } from '../../api/types';
import { TEXT } from '../../text/en';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { IndiaTime } from '../../ui/IndiaTime';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { useLinkToken } from './linkToken';
import { LinkDead, PublicFrame } from './PublicFrame';

type KeyClaimPeek = Schemas['KeyClaimPeek'];
type ApiKeyIssued = Schemas['ApiKeyIssued'];

export default function ClaimKey() {
  const { token, forget } = useLinkToken('oni.claim', '/claim-key');
  const [dead, setDead] = useState(() => token === null);
  const [issued, setIssued] = useState<ApiKeyIssued | null>(null);
  const write = useWrite();
  const peek = useApi<KeyClaimPeek>(async (signal) => {
    if (!token) throw new ApiError(404, 'INVITE_NOT_FOUND', TEXT.join.deadBody, null);
    try {
      return await api<KeyClaimPeek>('GET', `/api/v1/public/api-key-claims/${token}`, { auth: 'none', signal });
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) { forget(); setDead(true); }
      throw e;
    }
  }, [token]);

  const collect = () => {
    void write.run(async () => {
      try {
        const answer = await api<ApiKeyIssued>('POST', `/api/v1/public/api-key-claims/${token}`,
          { auth: 'none', body: { claim: true } });
        forget();
        setIssued(answer);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) { forget(); setDead(true); return; }
        throw e;
      }
    });
  };

  let body;
  if (dead) body = <LinkDead />;
  else if (issued) {
    body = (
      <div className="notice tone-warning key-once">
        <h2>{TEXT.claim.keyTitle}</h2>
        <p><strong>{TEXT.claim.storeNow}</strong></p>
        <p><code className="secret">{issued.key}</code></p>
        <p className="muted">{TEXT.claim.prefix} <code>{issued.key_prefix}</code></p>
      </div>
    );
  } else {
    body = (
      <StateView result={peek}>
        {(p) => (
          <>
            <p>{TEXT.claim.intro(p.key_name)} {TEXT.join.sentTo(p.destination_mask)} <IndiaTime iso={p.expires_at} />.</p>
            <ErrorNotice error={write.error} />
            <button type="button" className="primary" disabled={write.busy} onClick={collect}>{TEXT.claim.show}</button>
          </>
        )}
      </StateView>
    );
  }
  return <PublicFrame title={TEXT.publicPages.claimKey}>{body}</PublicFrame>;
}
