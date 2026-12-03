/**
 * The patient's credentials in THIS TAB only (plan WEB A20, W-2): `sessionStorage['onp.link']` (the texted link's
 * token, and the code step in progress so a reload — a phone discarding the tab while the patient reads the SMS —
 * keeps the flow) and `sessionStorage['onp.session']` (the 30-minute session for ONE order from /patient-links/verify).
 * Nothing about the order or the patient is ever stored: tokens, ids, times only. No other browser storage, no cookies.
 */
import type { NavType } from '../auth/restore';

export const LINK_KEY = 'onp.link';
export const PATIENT_SESSION_KEY = 'onp.session';
/** A stored link or session older than this (no activity) is not trusted when the tab comes back (W-2). */
export const PATIENT_RESTORE_IDLE_MINUTES = 15;
const TOKEN_IN_FRAGMENT = /^#(onp_[A-Za-z0-9_-]{20,100})$/;
const TOUCH_EVERY_MS = 30_000;

export interface StoredLink {
  token: string;
  lastActivityAt: number;
  /** The code step in progress (ids and times only). */
  challengeId?: string;
  codeSentAt?: number;
  codeExpiresInSeconds?: number;
}

export interface StoredPatientSession {
  token: string;
  /** The SERVER's end of the session (its own clock). */
  expiresAt: string;
  lastActivityAt: number;
  /** The server's clock minus this phone's when the session began (ms; web review r1, Y-5). */
  offsetMs?: number;
}

function read<T>(key: string, ok: (v: T) => boolean): T | null {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as T;
    return ok(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

const isLink = (v: StoredLink) => Boolean(v) && typeof v.token === 'string' && v.token.startsWith('onp_')
  && typeof v.lastActivityAt === 'number';
const isSession = (v: StoredPatientSession) => Boolean(v) && typeof v.token === 'string' && v.token.length > 0
  && typeof v.expiresAt === 'string' && typeof v.lastActivityAt === 'number';

export const linkStore = {
  read: (): StoredLink | null => read<StoredLink>(LINK_KEY, isLink),
  save: (v: StoredLink): void => sessionStorage.setItem(LINK_KEY, JSON.stringify(v)),
  clear: (): void => sessionStorage.removeItem(LINK_KEY),
};

export const patientSessionStore = {
  read: (): StoredPatientSession | null => read<StoredPatientSession>(PATIENT_SESSION_KEY, isSession),
  save: (v: StoredPatientSession): void => sessionStorage.setItem(PATIENT_SESSION_KEY, JSON.stringify(v)),
  clear: (): void => sessionStorage.removeItem(PATIENT_SESSION_KEY),
};

/**
 * The texted link is `<web>/o#onp_…`: the token is in the FRAGMENT (never sent to any server by the browser). Take it,
 * keep it in this tab's sessionStorage and remove it from the address bar and history at once (`replaceState`).
 * A new link replaces any older link and session in this tab (it may be another order). Returns whether one was taken.
 */
export function takeTokenFromFragment(now: number = Date.now()): boolean {
  const hash = window.location.hash;
  if (!hash) return false;
  window.history.replaceState(window.history.state, '', window.location.pathname);
  const m = TOKEN_IN_FRAGMENT.exec(hash);
  if (!m) return false;
  const old = linkStore.read();
  if (old?.token !== m[1]) patientSessionStore.clear();
  linkStore.save({ token: m[1] as string, lastActivityAt: now });
  return true;
}

/**
 * On every start of the patient pages (W-2): a stored session is kept only if it has not expired, the tab was not
 * restored from history and it was used within the idle limit; a stored link only on the same idle and history rules.
 * There is no patient sign-out route: discarding means forgetting (the server session ends by itself).
 */
export function restorePatient(now: number, navType: NavType): void {
  const limit = PATIENT_RESTORE_IDLE_MINUTES * 60_000;
  const session = patientSessionStore.read();
  if (session) {
    const expires = Date.parse(session.expiresAt);
    // The end is the server's time: compared with the server's clock as known when the session began (Y-5).
    const serverTime = now + (session.offsetMs ?? 0);
    const live = !Number.isNaN(expires) && serverTime < expires && now - session.lastActivityAt <= limit
      && navType !== 'back_forward';
    if (!live) patientSessionStore.clear();
  }
  const link = linkStore.read();
  if (link && (now - link.lastActivityAt > limit || navType === 'back_forward')) linkStore.clear();
}

/** The patient did something: remember it for the restore rule (at most every 30 s). */
export function touchPatient(now: number = Date.now()): void {
  const link = linkStore.read();
  if (link && now - link.lastActivityAt >= TOUCH_EVERY_MS) linkStore.save({ ...link, lastActivityAt: now });
  const s = patientSessionStore.read();
  if (s && now - s.lastActivityAt >= TOUCH_EVERY_MS) patientSessionStore.save({ ...s, lastActivityAt: now });
}
