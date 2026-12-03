/**
 * Invite and key-claim links in the address (plan WEB B10 web half; review r1 SEC-2). No React here: the ENTRY chunk
 * (src/boot.ts) calls `scrubLinkAddress()` before the router starts, as it does for the patient's `/o#onp_…`, so the
 * token leaves the address bar even if the public chunk then fails to download.
 *
 * Two link shapes are accepted:
 * - `/join#oni_…`, `/claim-key#oni_…` — the token in the FRAGMENT, which a browser never sends to any server (the
 *   shape the network moves its texts to; plan WEB B10);
 * - `/join/oni_…`, `/claim-key/oni_…` — the old PATH form, which `backend/app/joining/service.py` still texts today and
 *   which links already sent carry. Its document request has already reached the server by the time this runs (the
 *   proxy must not log those paths — backend/README.md "Public endpoints and the proxy"); from here on the token
 *   travels only in POST bodies, as for the fragment form.
 *
 * The token is kept in THIS TAB's sessionStorage with the time of its last use (the restore rule, W-2 / SEC-4) and the
 * address becomes the bare page. A new link replaces an older one in the tab; a malformed one is dropped (the page then
 * says the link cannot be used).
 */
export const INVITE_TOKEN_KEY = 'oni.invite';
export const CLAIM_TOKEN_KEY = 'oni.claim';

const PAGE_KEYS = { '/join': INVITE_TOKEN_KEY, '/claim-key': CLAIM_TOKEN_KEY } as const;
export type LinkPage = keyof typeof PAGE_KEYS;
/** Server-made handle `oni_` + URL-safe characters (backend/app/security/identifiers.py; TokenIn ≤ 200). */
const TOKEN_SHAPE = /^oni_[A-Za-z0-9_-]{20,190}$/;
const OLD_PATH = /^\/(join|claim-key)\/([^/]+)\/?$/;

export interface FoundLink { page: LinkPage; key: string; token: string | null }

function isPage(p: string): p is LinkPage {
  return p === '/join' || p === '/claim-key';
}

/** The link this address carries (fragment or old path form), or null for any other address. `token` is null when
 *  the address carries something that is not a token. */
export function linkInAddress(pathname: string, hash: string): FoundLink | null {
  if (isPage(pathname) && hash.length > 1) {
    const raw = hash.slice(1);
    return { page: pathname, key: PAGE_KEYS[pathname], token: TOKEN_SHAPE.test(raw) ? raw : null };
  }
  const m = OLD_PATH.exec(pathname);
  if (m) {
    const page = `/${m[1]}` as LinkPage;
    const raw = m[2] ?? '';
    return { page, key: PAGE_KEYS[page], token: TOKEN_SHAPE.test(raw) ? raw : null };
  }
  return null;
}

/** Keep (or, for a malformed link, forget) the link's token in this tab. */
export function keepLinkToken(found: FoundLink, now: number = Date.now()): void {
  if (found.token) sessionStorage.setItem(found.key, JSON.stringify({ token: found.token, lastActivityAt: now }));
  else sessionStorage.removeItem(found.key);
}

/** Entry chunk: take an invite or claim token out of the browser's address at once (`replaceState`). */
export function scrubLinkAddress(now: number = Date.now()): boolean {
  const found = linkInAddress(window.location.pathname, window.location.hash);
  if (!found) return false;
  keepLinkToken(found, now);
  window.history.replaceState(window.history.state, '', found.page);
  return true;
}
