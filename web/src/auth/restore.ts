import { api } from '../api/client';
import { sessionStore } from './session';

export type NavType = 'navigate' | 'reload' | 'back_forward' | 'prerender';

/** How this page was opened (a tab restored from history reports `back_forward`). */
export function navigationType(): NavType {
  const entry = performance.getEntriesByType?.('navigation')?.[0] as PerformanceNavigationTiming | undefined;
  const type = entry?.type;
  return type === 'reload' || type === 'back_forward' || type === 'prerender' ? type : 'navigate';
}

/**
 * On every app start (W-2): a stored session is live ONLY if its idle limit has not passed, it has not expired, and
 * the page was not restored from history. Otherwise the server is told (POST /auth/sign-out, sent while the token is
 * still readable) and the tab forgets it. the tab's session storage is NOT "gone when the tab closes": browsers restore it.
 */
export function restoreOrDiscard(now: number, idleMinutes: number, navType: NavType): 'live' | 'discarded' {
  const s = sessionStore.read();
  if (!s) return 'discarded';
  const expires = Date.parse(s.expiresAt);
  const idle = now - s.lastActivityAt > idleMinutes * 60_000;
  if (!idle && !Number.isNaN(expires) && now < expires && navType !== 'back_forward') return 'live';
  // The request's headers are built synchronously from the store before api() first awaits — then the store is cleared.
  void api('POST', '/api/v1/auth/sign-out', { auth: 'session' }).catch(() => undefined);
  sessionStore.clear();
  return 'discarded';
}
