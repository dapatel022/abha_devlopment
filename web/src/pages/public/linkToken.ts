/**
 * A texted link's token leaves the address bar at once (Global Constraints; security minor): it is kept in this tab's
 * sessionStorage with the time of the last use (so a phone's reload keeps the flow) and the address becomes `/join` or
 * `/claim-key`. Only the tab's own session history is cleaned this way: the browser's global history and address-bar
 * suggestions may still hold the first address (web review r1, SEC-2 — moving the token into the fragment and a POST body
 * is Part B task B10).
 *
 * The restore rule (W-2, web review r1 SEC-4) applies as to every stored credential: a stored link is forgotten — before
 * any request — when the tab was restored from history (back/forward), or was not used for 15 minutes. The token is
 * also removed when the link is used up or found dead.
 */
import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router';
import { navigationType } from '../../auth/restore';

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
  const { token: fromPath } = useParams();
  const navigate = useNavigate();
  const [token] = useState(() => fromPath ?? restoredLinkToken(storageKey));
  useEffect(() => {
    if (!fromPath) return;
    sessionStorage.setItem(storageKey, JSON.stringify({ token: fromPath, lastActivityAt: Date.now() }));
    navigate(bare, { replace: true });
  }, [fromPath, storageKey, bare, navigate]);
  return { token, forget: () => sessionStorage.removeItem(storageKey) };
}
