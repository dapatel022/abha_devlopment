/**
 * A key-claim link (`/claim-key#<token>`, or the old `/claim-key/<token>`; plan WEB A8, B10): peek, then ONE press
 * collects the key, shown once with "store it now". The token goes ONLY in POST bodies: `POST /public/api-key-claims/
 * peek {token}` and `POST /public/api-key-claims/collect {token, claim: true}` (backend/app/joining/router.py, B10). The key lives only in this component's memory: never stored,
 * never logged, gone when the page is left, when "I have stored it" is pressed, or after 10 minutes — a public page on
 * a shared PC has no idle sign-out (web review r1, Y-14 / SEC-4) — and on `pagehide` / a back/forward-cache restore
 * (web review r2, SEC2-3). A lost collect answer retries the same claim (API2-22).
 */
import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { api } from '../../api/client';
import { ApiError, kindOf } from '../../api/errors';
import type { Schemas } from '../../api/types';
import { TEXT } from '../../text/en';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { IndiaTime } from '../../ui/IndiaTime';
import { ShownOnce } from '../../ui/ShownOnce';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';
import { CLAIM_TOKEN_KEY } from './linkAddress';
import { useBfcacheForget, useLinkToken } from './linkToken';
import { LinkDead, PublicFrame } from './PublicFrame';

type KeyClaimPeek = Schemas['KeyClaimPeek'];
type ApiKeyIssued = Schemas['ApiKeyIssued'];
/** How long a collected key stays on the screen. */
export const KEY_SHOWN_MS = 10 * 60_000;

export default function ClaimKey() {
  const { token, forget } = useLinkToken(CLAIM_TOKEN_KEY, '/claim-key');
  const [dead, setDead] = useState(() => token === null);
  const [issued, setIssued] = useState<ApiKeyIssued | null>(null);
  const [gone, setGone] = useState(false);
  // API2-22: the answer to a collect was lost (network, time-out, 5xx) — the key may exist; the next press tries the
  // SAME claim once more, and a 404 then means "made but not shown", never "this link was never valid".
  const [lost, setLost] = useState(false);
  const [lostThenUsed, setLostThenUsed] = useState(false);
  const write = useWrite();
  useEffect(() => {
    if (!issued) return undefined;
    const t = window.setTimeout(() => { setIssued(null); setGone(true); }, KEY_SHOWN_MS);
    return () => window.clearTimeout(t);
  }, [issued]);
  // SEC2-3 (Z-14): a page put into the back/forward cache drops the key at once (its timers would be frozen there) and
  // forgets the token; a page restored from it shows neither — a shared PC's next person may press Back.
  const shown = useRef({ issued, gone });
  shown.current = { issued, gone };
  const dropKey = () => { if (shown.current.issued) { setIssued(null); setGone(true); return true; } return false; };
  // AA-6 (SEC3-1): drawn SYNCHRONOUSLY in the handler (flushSync) — a page entering the cache is frozen right after
  // `pagehide`, so a queued render would leave the key in the cached page.
  useBfcacheForget(() => { flushSync(() => { dropKey(); }); forget(); }, () => {
    // Back from the cache: the key is never on screen again; before any key was shown, the claim is closed (the
    // forgotten token cannot be used) — "gone" stays "gone".
    if (!dropKey() && !shown.current.gone) setDead(true);
  });
  const peek = useApi<KeyClaimPeek>(async (signal) => {
    if (!token) throw new ApiError(404, 'INVITE_NOT_FOUND', TEXT.join.deadBody, null);
    try {
      return await api<KeyClaimPeek>('POST', '/api/v1/public/api-key-claims/peek',
        { auth: 'none', signal, body: { token } satisfies Schemas['TokenIn'] });
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) { forget(); setDead(true); }
      throw e;
    }
  }, [token]);

  const collect = () => {
    void write.run(async () => {
      try {
        const answer = await api<ApiKeyIssued>('POST', '/api/v1/public/api-key-claims/collect',
          { auth: 'none', body: { token: token ?? '', claim: true } satisfies Schemas['KeyClaimCollectIn'] });
        forget();
        setLost(false);
        setIssued(answer);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          forget();
          if (lost) setLostThenUsed(true); else setDead(true);
          return;
        }
        const kind = e instanceof ApiError ? kindOf(e) : 'network';
        if (kind === 'network' || kind === 'server') { setLost(true); return; }
        throw e;
      }
    });
  };

  let body;
  if (lostThenUsed) {
    body = <div role="alert" className="notice tone-warning"><p>{TEXT.claim.lostThenUsed}</p></div>;
  } else if (dead) body = <LinkDead />;
  else if (issued) {
    body = (
      <ShownOnce title={TEXT.claim.keyTitle} value={issued.key} onDone={() => { setIssued(null); setGone(true); }}>
        <p>{TEXT.claim.clearsAfter}</p>
        <p className="muted">{TEXT.claim.prefix} <code>{issued.key_prefix}</code></p>
      </ShownOnce>
    );
  } else if (gone) {
    body = <p role="status" className="notice tone-info">{TEXT.claim.gone}</p>;
  } else {
    body = (
      <StateView result={peek}>
        {(p) => (
          <>
            <p>{TEXT.claim.intro(p.key_name)} {TEXT.join.sentTo(p.destination_mask)} <IndiaTime iso={p.expires_at} />.</p>
            {lost ? <div role="alert" className="notice tone-warning"><p>{TEXT.claim.lostAnswer}</p></div> : null}
            <ErrorNotice error={write.error} />
            <button type="button" className="primary" disabled={write.busy} onClick={collect}>{TEXT.claim.show}</button>
          </>
        )}
      </StateView>
    );
  }
  return <PublicFrame title={TEXT.publicPages.claimKey}>{body}</PublicFrame>;
}
