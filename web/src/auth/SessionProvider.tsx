import { useBfcacheCurtain } from '../ui/bfcacheCurtain';
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { api, onMembershipNotAccepted, onSessionInvalid, setCredentialSource } from '../api/client';
import type { Schemas } from '../api/types';
import { clearTestNames } from '../ui/testNames';
import { safeNext } from './next';
import { navigationType, restoreOrDiscard } from './restore';
import { asRole, type Role } from './roles';
import { sessionStore } from './session';

export type Me = Schemas['Me'];
export type Membership = Schemas['MembershipOut'];
export type SignedIn = Schemas['SignedIn'];

/** Browser idle limit (WD-4, OD-W2): 15 minutes; the server's own limit is 30 (B4). */
export const IDLE_MINUTES = 15;

export interface SessionValue {
  status: 'checking' | 'signed_out' | 'unreachable' | 'ready';
  me: Me | null;
  /** The membership this tab acts for (sent as X-Membership-Id), or null when none is chosen yet. */
  membership: Membership | null;
  role: Role | null;
  /** Why this tab was signed out: by the app itself (idle, a restored tab — web review r1, Y-11) or by the SERVER
   *  (401 INVALID_SESSION: its 30-minute idle limit, B4; 12 hours; a sign-out elsewhere — plan WEB C2). Sign-in says so. */
  endedBy: 'idle' | 'server' | null;
  signIn(s: SignedIn): void;
  choose(membershipId: string): void;
  signOut(opts?: { reason?: 'idle' }): Promise<void>;
  refreshMe(): Promise<void>;
  retry(): void;
}

const SessionContext = createContext<SessionValue | null>(null);

export function useSession(): SessionValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error('useSession outside SessionProvider');
  return value;
}

function pick(me: Me, wanted: string | null): Membership | null {
  const found = me.memberships.find((m) => m.id === wanted);
  if (found) return found;
  return me.memberships.length === 1 ? me.memberships[0]! : null;
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const location = useLocation();
  const [status, setStatus] = useState<SessionValue['status']>('checking');
  const [me, setMe] = useState<Me | null>(null);
  const [membershipId, setMembershipId] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [endedBy, setEndedBy] = useState<'idle' | 'server' | null>(null);

  const forget = useCallback(() => {
    sessionStore.clear();
    clearTestNames();
    setMe(null);
    setMembershipId(null);
    setStatus('signed_out');
  }, []);

  useEffect(() => {
    setCredentialSource({
      session: () => {
        const s = sessionStore.read();
        return s ? { token: s.token, membershipId: s.membershipId } : null;
      },
      patient: () => null,
    });
  }, []);

  // App start: is the stored session still live (W-2)? Then who is this person (GET /auth/me)?
  useEffect(() => {
    let current = true;
    const hadSession = sessionStore.read() !== null;
    if (attempt === 0 && restoreOrDiscard(Date.now(), IDLE_MINUTES, navigationType()) === 'discarded') {
      if (hadSession) setEndedBy('idle');
      setStatus('signed_out');
      return undefined;
    }
    if (!sessionStore.read()) { setStatus('signed_out'); return undefined; }
    setStatus('checking');
    api<Me>('GET', '/api/v1/auth/me').then((answer) => {
      if (!current) return;
      const chosen = pick(answer, sessionStore.read()?.membershipId ?? null);
      sessionStore.setMembership(chosen?.id ?? null);
      setMe(answer);
      setMembershipId(chosen?.id ?? null);
      setStatus('ready');
    }, () => {
      if (!current) return;
      if (!sessionStore.read()) setStatus('signed_out');
      else setStatus('unreachable');
    });
    return () => { current = false; };
  }, [attempt]);

  // The session (or the membership it acts for) is gone: forget everything and unmount every page at once. A 403
  // MEMBERSHIP_NOT_YOURS leaves the session itself valid on the server: it is signed out there first (SEC-13, API-10).
  useEffect(() => onSessionInvalid((why) => {
    const here = `${location.pathname}${location.search}`;
    if (why === 'MEMBERSHIP_NOT_YOURS') void api('POST', '/api/v1/auth/sign-out').catch(() => undefined);
    // B4 (plan WEB C2): a session the SERVER ended (idle 30 minutes, 12 hours, signed out elsewhere) says so — also
    // through the shell's own redirect, which may run first (useNextParam).
    setEndedBy(why === 'INVALID_SESSION' ? 'server' : null);
    forget();
    const ended = why === 'INVALID_SESSION' ? '&why=ended' : '';
    navigate(`/sign-in?next=${encodeURIComponent(safeNext(here))}${ended}`, { replace: true });
  }), [forget, navigate, location.pathname, location.search]);

  // AA-6 (SEC3-1): hidden synchronously as the page enters the cache; shown after the restore below re-rendered it.
  useBfcacheCurtain();
  // A page restored from the back/forward cache is a back/forward navigation: the restore rule (W-2) applies at once,
  // before the old page can be read (SEC-9). restoreOrDiscard tells the server and clears the store.
  useEffect(() => {
    const onShow = (e: PageTransitionEvent | Event) => {
      if (!(e as PageTransitionEvent).persisted || !sessionStore.read()) return;
      restoreOrDiscard(Date.now(), IDLE_MINUTES, 'back_forward');
      forget();
      setEndedBy('idle');
      navigate('/sign-in?why=idle', { replace: true });
    };
    window.addEventListener('pageshow', onShow);
    return () => window.removeEventListener('pageshow', onShow);
  }, [forget, navigate]);

  // The membership waits for this person's own acceptance: the account page lists it with Accept / Decline. The choice
  // is kept (clearing it here made the route guard redirect again and lose the explanation).
  useEffect(() => onMembershipNotAccepted(() => {
    navigate('/account', { replace: true, state: { reason: 'not_accepted' } });
  }), [navigate]);

  const signIn = useCallback((s: SignedIn) => {
    // A new sign-in in a tab that still holds another session: that one is signed out on the server first (SEC-13).
    // The request's headers are built from the store synchronously, before the new token replaces it.
    const old = sessionStore.read();
    if (old && old.token !== s.session_token) void api('POST', '/api/v1/auth/sign-out').catch(() => undefined);
    setEndedBy(null);
    const only = s.memberships.length === 1 ? s.memberships[0]!.id : null;
    sessionStore.save({ token: s.session_token, expiresAt: s.expires_at, membershipId: only, lastActivityAt: Date.now() });
    setMe({ user: s.user, memberships: s.memberships, pending_memberships: s.pending_memberships });
    setMembershipId(only);
    setStatus('ready');
  }, []);

  const choose = useCallback((id: string) => {
    clearTestNames();
    sessionStore.setMembership(id);
    setMembershipId(id);
  }, []);

  // An idle sign-out keeps a safe way back to the same page and says why on the sign-in page (Y-11, UX-10).
  const signOut = useCallback(async (opts: { reason?: 'idle' } = {}) => {
    const here = `${location.pathname}${location.search}`;
    const request = api('POST', '/api/v1/auth/sign-out').catch(() => undefined);
    forget();
    if (opts.reason === 'idle') {
      setEndedBy('idle');
      navigate(`/sign-in?next=${encodeURIComponent(safeNext(here))}&why=idle`, { replace: true });
    } else {
      setEndedBy(null);
      navigate('/sign-in', { replace: true });
    }
    await request;
  }, [forget, navigate, location.pathname, location.search]);

  const refreshMe = useCallback(async () => {
    const answer = await api<Me>('GET', '/api/v1/auth/me');
    const chosen = pick(answer, sessionStore.read()?.membershipId ?? null);
    sessionStore.setMembership(chosen?.id ?? null);
    setMe(answer);
    setMembershipId(chosen?.id ?? null);
  }, []);

  const membership = me?.memberships.find((m) => m.id === membershipId) ?? null;
  const value = useMemo<SessionValue>(() => ({
    status, me, membership, role: asRole(membership?.role), endedBy, signIn, choose, signOut, refreshMe,
    retry: () => setAttempt((n) => n + 1),
  }), [status, me, membership, endedBy, signIn, choose, signOut, refreshMe]);

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}
