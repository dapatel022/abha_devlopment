/**
 * The patient's door (plan WEB A20; backend/app/orders/router_patient.py): link (in the URL fragment) → peek (only the
 * phone mask) → a code to the order's phone → a 30-minute session for ONE order (`X-Patient-Token`). The token travels
 * only in POST bodies (peek/otp/verify), never in a path or query. This provider never touches the dashboard session.
 *
 * Stages: no_link · checking · code · not_found · cancelled · ended · order. A 401 PATIENT_SESSION_INVALID (the session
 * ended, or the order changed under it) checks the LINK again: 410 → "cancelled", 404 → "not found", else the code step.
 * On "not found" the dead token is forgotten in the tab but kept in MEMORY (`renewToken`) for one "Text me a new link"
 * press (plan WEB C1, B1b: `renew` finds an expired or replaced link by its token).
 */
import { useBfcacheCurtain } from '../ui/bfcacheCurtain';
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { api, onPatientSessionInvalid, serverNow, serverOffsetMs, setCredentialSource } from '../api/client';
import { ApiError } from '../api/errors';
import type { Schemas } from '../api/types';
import { navigationType } from '../auth/restore';
import { asApiError } from '../ui/useWrite';
import { linkStore, patientSessionStore, restorePatient, takeTokenFromFragment, touchPatient } from './linkTokens';

export type Stage = 'no_link' | 'checking' | 'code' | 'not_found' | 'cancelled' | 'ended' | 'order';

export interface PatientContext {
  stage: Stage;
  phoneMask: string | null;
  sessionExpiresAt: string | null;
  /** A failure of the link check that is not "not found"/"cancelled" (network, server). */
  checkError: ApiError | null;
  /** Look at the link again; `thenSend` sends a new code as soon as the link is found good (one press, UX-20). */
  recheck(opts?: { thenSend?: boolean }): void;
  /** A code is to be sent as soon as the code step opens (taken once by the code step). */
  takeSendRequest(): boolean;
  /** The code was accepted: keep the session and open the order. */
  signedIn(s: Schemas['PatientSessionOut']): void;
  /** End this visit on this phone (idle on a shared phone, session over, or the person's own press). */
  endVisit(): void;
  /** On "not found": the link that no longer opens (memory only — never stored), for "Text me a new link" (C1). */
  renewToken: string | null;
}

/** What counts as the patient using the page — for the restore rule and the shared-phone idle end alike. */
export const PATIENT_ACTIVITY = ['pointerdown', 'keydown', 'touchstart', 'scroll', 'wheel'] as const;

const PATIENT_SOURCE = { session: () => null, patient: () => patientSessionStore.read()?.token ?? null };

const Ctx = createContext<PatientContext | null>(null);

export function usePatient(): PatientContext {
  const v = useContext(Ctx);
  if (!v) throw new Error('usePatient outside PatientProvider');
  return v;
}

function startStage(): Stage {
  if (patientSessionStore.read()) return 'order';
  return linkStore.read() ? 'checking' : 'no_link';
}

export function PatientProvider({ children }: { children: ReactNode }) {
  // Before the first render: forget what may not be trusted, then take a newly arrived link (W-2).
  const [initial] = useState(() => {
    restorePatient(Date.now(), navigationType());
    takeTokenFromFragment();
    // Registered before any child reads (children's effects run before this component's own).
    setCredentialSource(PATIENT_SOURCE);
    return startStage();
  });
  const [stage, setStage] = useState<Stage>(initial);
  const [phoneMask, setPhoneMask] = useState<string | null>(null);
  const [checkError, setCheckError] = useState<ApiError | null>(null);
  const [expiresAt, setExpiresAt] = useState<string | null>(() => patientSessionStore.read()?.expiresAt ?? null);
  const [checks, setChecks] = useState(0);
  const [renewToken, setRenewToken] = useState<string | null>(null);
  const sendRequested = useRef(false);
  const stageRef = useRef(stage);
  stageRef.current = stage;

  useEffect(() => {
    setCredentialSource(PATIENT_SOURCE);
    return () => { setCredentialSource({ session: () => null, patient: () => null }); };
  }, []);

  // The session failed: forget it and look at the link again.
  useEffect(() => onPatientSessionInvalid(() => {
    patientSessionStore.clear();
    setExpiresAt(null);
    setStage(linkStore.read() ? 'checking' : 'no_link');
    setChecks((n) => n + 1);
  }), []);

  // Peek: what the link may still do (only the phone mask comes back).
  useEffect(() => {
    if (stage !== 'checking') return undefined;
    const link = linkStore.read();
    if (!link) { setStage('no_link'); return undefined; }
    let current = true;
    setCheckError(null);
    api<Schemas['LinkPeek']>('POST', '/api/v1/patient-links/peek', { auth: 'none', body: { token: link.token } })
      .then((peek) => {
        if (!current) return;
        setPhoneMask(peek.phone_mask);
        setStage('code');
      }, (e: unknown) => {
        if (!current) return;
        const err = asApiError(e);
        if (err.status === 410) { linkStore.clear(); setStage('cancelled'); return; }
        if (err.status === 404 || err.status === 422) {
          linkStore.clear();
          setRenewToken(err.status === 404 ? link.token : null);
          setStage('not_found');
          return;
        }
        setCheckError(err);
      });
    return () => { current = false; };
  }, [stage, checks]);

  // Activity keeps the restore rule's clock (W-2) — the same activity the idle limit counts, scrolling too (API-29).
  useEffect(() => {
    const onActivity = () => touchPatient();
    for (const name of PATIENT_ACTIVITY) window.addEventListener(name, onActivity, { capture: true, passive: true });
    return () => {
      for (const name of PATIENT_ACTIVITY) window.removeEventListener(name, onActivity, { capture: true });
    };
  }, []);

  // AA-6 (SEC3-1): hidden synchronously as the page enters the cache; shown after the restore below re-rendered it.
  useBfcacheCurtain();
  // A page restored from the back/forward cache is a back/forward navigation: forget at once (W-2, SEC-9).
  useEffect(() => {
    const onShow = (e: Event) => {
      if (!(e as PageTransitionEvent).persisted) return;
      restorePatient(Date.now(), 'back_forward');
      setExpiresAt(null);
      setStage(startStage());
    };
    window.addEventListener('pageshow', onShow);
    return () => window.removeEventListener('pageshow', onShow);
  }, []);

  const endVisit = useCallback(() => {
    patientSessionStore.clear();
    setExpiresAt(null);
    setStage(linkStore.read() ? 'ended' : 'no_link');
  }, []);

  // The server session ends at expires_at (the SERVER's clock — a phone's clock may be wrong by half an hour, Y-5).
  // After a reload no answer has told this page load the server's time yet: the offset stored with the session at
  // sign-in stands in until one does (web review r2, Z-10 / API2-4).
  useEffect(() => {
    if (stage !== 'order' || !expiresAt) return undefined;
    const known = serverOffsetMs() !== 0;
    const now = known ? serverNow() : Date.now() + (patientSessionStore.read()?.offsetMs ?? 0);
    const left = Date.parse(expiresAt) - now;
    const timer = window.setTimeout(endVisit, Math.max(0, left));
    return () => window.clearTimeout(timer);
  }, [stage, expiresAt, endVisit]);

  const signedIn = useCallback((s: Schemas['PatientSessionOut']) => {
    patientSessionStore.save({ token: s.access_token, expiresAt: s.expires_at, lastActivityAt: Date.now(),
      offsetMs: serverOffsetMs() });
    const link = linkStore.read();
    if (link) linkStore.save({ token: link.token, lastActivityAt: Date.now() });
    setExpiresAt(s.expires_at);
    setStage('order');
  }, []);

  const recheck = useCallback((opts: { thenSend?: boolean } = {}) => {
    sendRequested.current = Boolean(opts.thenSend);
    setStage(linkStore.read() ? 'checking' : 'no_link');
    setChecks((n) => n + 1);
  }, []);

  const takeSendRequest = useCallback(() => {
    const wanted = sendRequested.current;
    sendRequested.current = false;
    return wanted;
  }, []);

  const value = useMemo<PatientContext>(() => ({ stage, phoneMask, sessionExpiresAt: expiresAt, checkError, recheck,
    takeSendRequest, signedIn, endVisit, renewToken: stage === 'not_found' ? renewToken : null }), [stage, phoneMask,
    expiresAt, checkError, recheck, takeSendRequest, signedIn, endVisit, renewToken]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
