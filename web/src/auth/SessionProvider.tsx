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
  signIn(s: SignedIn): void;
  choose(membershipId: string): void;
  signOut(): Promise<void>;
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
    if (attempt === 0 && restoreOrDiscard(Date.now(), IDLE_MINUTES, navigationType()) === 'discarded') {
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

  // The session (or the membership it acts for) is gone: forget everything and unmount every page at once.
  useEffect(() => onSessionInvalid(() => {
    const here = `${location.pathname}${location.search}`;
    forget();
    navigate(`/sign-in?next=${encodeURIComponent(safeNext(here))}`, { replace: true });
  }), [forget, navigate, location.pathname, location.search]);

  // The membership waits for this person's own acceptance: the account page lists it with Accept / Decline. The choice
  // is kept (clearing it here made the route guard redirect again and lose the explanation).
  useEffect(() => onMembershipNotAccepted(() => {
    navigate('/account', { replace: true, state: { reason: 'not_accepted' } });
  }), [navigate]);

  const signIn = useCallback((s: SignedIn) => {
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

  const signOut = useCallback(async () => {
    const request = api('POST', '/api/v1/auth/sign-out').catch(() => undefined);
    forget();
    navigate('/sign-in', { replace: true });
    await request;
  }, [forget, navigate]);

  const refreshMe = useCallback(async () => {
    const answer = await api<Me>('GET', '/api/v1/auth/me');
    const chosen = pick(answer, sessionStore.read()?.membershipId ?? null);
    sessionStore.setMembership(chosen?.id ?? null);
    setMe(answer);
    setMembershipId(chosen?.id ?? null);
  }, []);

  const membership = me?.memberships.find((m) => m.id === membershipId) ?? null;
  const value = useMemo<SessionValue>(() => ({
    status, me, membership, role: asRole(membership?.role), signIn, choose, signOut, refreshMe,
    retry: () => setAttempt((n) => n + 1),
  }), [status, me, membership, signIn, choose, signOut, refreshMe]);

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}
