/**
 * A texted link's token leaves the address bar at once (Global Constraints; security minor): it is kept in this tab's
 * sessionStorage with the time of the last use (so a phone's reload keeps the flow) and the address becomes `/join` or
 * `/claim-key`. The entry chunk does this first (`linkAddress.ts`, src/boot.ts); this hook does it again for an address
 * the router itself was given (an in-app move). The token arrives in the FRAGMENT (`/join#oni_…`, never sent to a
 * server) or in the old path form of links already texted (`/join/oni_…`), and goes to the API only in POST bodies
 * (plan WEB B10 web half, SEC-2). `replaceState` cleans the tab's own session history only; the old path form's first
 * address may stay in the browser's global history.
 *
 * The restore rule (W-2, web review r1 SEC-4) applies as to every stored credential: a stored link is forgotten — before
 * any request — when the tab was restored from history (back/forward), or was not used for 15 minutes. The token is
 * also removed when the link is used up or found dead.
 */
import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { navigationType } from '../../auth/restore';
import { keepLinkToken, linkInAddress } from './linkAddress';

export const LINK_RESTORE_IDLE_MINUTES = 15;

interface Stored { token: string; lastActivityAt: number }

function readStored(key: string): Stored | null {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw) return null;
    const v = JSON.parse(raw) as Stored;
    return typeof v?.token === 'string' && v.token.startsWith('oni_') && typeof v.lastActivityAt === 'number' ? v : null;
  } catch {
    return null;
  }
}

/** The stored token, if it may still be trusted when the page (re)starts; otherwise it is forgotten. */
export function restoredLinkToken(key: string, now: number = Date.now()): string | null {
  const stored = readStored(key);
  if (!stored) { sessionStorage.removeItem(key); return null; }
  if (navigationType() === 'back_forward' || now - stored.lastActivityAt > LINK_RESTORE_IDLE_MINUTES * 60_000) {
    sessionStorage.removeItem(key);
    return null;
  }
  return stored.token;
}

export function useLinkToken(storageKey: string, bare: '/join' | '/claim-key'): {
  token: string | null; forget(): void;
} {
  const location = useLocation();
  const navigate = useNavigate();
  const [token] = useState(() => {
    const found = linkInAddress(location.pathname, location.hash);
    if (found && found.key === storageKey) { keepLinkToken(found); return found.token; }
    return restoredLinkToken(storageKey);
  });
  const carriesToken = location.pathname !== bare || location.hash.length > 1;
  useEffect(() => {
    if (carriesToken) navigate(bare, { replace: true });
  }, [carriesToken, bare, navigate]);
  return { token, forget: () => sessionStorage.removeItem(storageKey) };
}
