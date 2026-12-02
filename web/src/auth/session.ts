/**
 * The dashboard session in THIS TAB only: `sessionStorage['ons.session']` (no other browser storage and no cookies —
 * Global Constraints, W-2). `lastActivityAt` is kept with the token so a tab the browser restores later can be judged
 * (restore.ts). Nothing about a patient is ever stored here: only the token, its expiry, the chosen membership id.
 */
export const SESSION_KEY = 'ons.session';
const TOUCH_EVERY_MS = 30_000;

export interface StoredSession {
  token: string;
  expiresAt: string;
  membershipId: string | null;
  lastActivityAt: number;
}

function valid(v: unknown): v is StoredSession {
  const s = v as StoredSession;
  return Boolean(s) && typeof s.token === 'string' && s.token.length > 0 && typeof s.expiresAt === 'string'
    && (s.membershipId === null || typeof s.membershipId === 'string') && typeof s.lastActivityAt === 'number';
}

export const sessionStore = {
  read(): StoredSession | null {
    try {
      const raw = sessionStorage.getItem(SESSION_KEY);
      if (!raw) return null;
      const parsed: unknown = JSON.parse(raw);
      return valid(parsed) ? parsed : null;
    } catch {
      return null;
    }
  },
  save(s: StoredSession): void {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(s));
  },
  clear(): void {
    sessionStorage.removeItem(SESSION_KEY);
  },
  setMembership(id: string | null): void {
    const s = sessionStore.read();
    if (s) sessionStore.save({ ...s, membershipId: id });
  },
};

/** A person did something: record it (at most every 30 s — a storage write per key press is wasteful). */
export function touchActivity(now: number = Date.now()): void {
  const s = sessionStore.read();
  if (s && now - s.lastActivityAt >= TOUCH_EVERY_MS) sessionStore.save({ ...s, lastActivityAt: now });
}
