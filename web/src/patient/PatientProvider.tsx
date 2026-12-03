/**
 * The patient's door (plan WEB A20; backend/app/orders/router_patient.py): link (in the URL fragment) → peek (only the
 * phone mask) → a code to the order's phone → a 30-minute session for ONE order (`X-Patient-Token`). The token travels
 * only in POST bodies (peek/otp/verify), never in a path or query. This provider never touches the dashboard session.
 *
 * Stages: no_link · checking · code · not_found · cancelled · ended · order. A 401 PATIENT_SESSION_INVALID (the session
 * ended, or the order changed under it) checks the LINK again: 410 → "cancelled", 404 → "not found", else the code step.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { api, onPatientSessionInvalid, setCredentialSource } from '../api/client';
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
  recheck(): void;
  /** The code was accepted: keep the session and open the order. */
  signedIn(s: Schemas['PatientSessionOut']): void;
  /** End this visit on this phone (idle on a shared phone, session over, or the person's own press). */
  endVisit(): void;
}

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
        if (err.status === 404 || err.status === 422) { linkStore.clear(); setStage('not_found'); return; }
        setCheckError(err);
      });
    return () => { current = false; };
  }, [stage, checks]);

  // Activity keeps the restore rule's clock (W-2).
  useEffect(() => {
    const onActivity = () => touchPatient();
    window.addEventListener('pointerdown', onActivity, { capture: true });
    window.addEventListener('keydown', onActivity, { capture: true });
    return () => {
      window.removeEventListener('pointerdown', onActivity, { capture: true });
      window.removeEventListener('keydown', onActivity, { capture: true });
    };
  }, []);

  const endVisit = useCallback(() => {
    patientSessionStore.clear();
    setExpiresAt(null);
    setStage(linkStore.read() ? 'ended' : 'no_link');
  }, []);

  // The server session ends at expires_at: so does the page.
  useEffect(() => {
    if (stage !== 'order' || !expiresAt) return undefined;
    const left = Date.parse(expiresAt) - Date.now();
    const timer = window.setTimeout(endVisit, Math.max(0, left));
    return () => window.clearTimeout(timer);
  }, [stage, expiresAt, endVisit]);

  const signedIn = useCallback((s: Schemas['PatientSessionOut']) => {
    patientSessionStore.save({ token: s.access_token, expiresAt: s.expires_at, lastActivityAt: Date.now() });
    const link = linkStore.read();
    if (link) linkStore.save({ token: link.token, lastActivityAt: Date.now() });
    setExpiresAt(s.expires_at);
    setStage('order');
  }, []);

  const recheck = useCallback(() => {
    setStage(linkStore.read() ? 'checking' : 'no_link');
    setChecks((n) => n + 1);
  }, []);

  const value = useMemo<PatientContext>(() => ({ stage, phoneMask, sessionExpiresAt: expiresAt, checkError, recheck,
    signedIn, endVisit }), [stage, phoneMask, expiresAt, checkError, recheck, signedIn, endVisit]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
