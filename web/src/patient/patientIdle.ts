/**
 * Shared family phones (OD-W9): once results are on screen, the visit ends after `minutes` without use
 * (`VITE_PATIENT_IDLE_MINUTES`, default 10). Activity = pointer, key, touch, scroll. A warning comes a minute before, with
 * a way to stay (web review r1, UX-21): a patient reading slowly, or showing the screen to a relative, is not cut off
 * without notice and made to spend another code. No timer runs while disabled.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { PATIENT_ACTIVITY } from './PatientProvider';

const WARN_MS = 60_000;

export function patientIdleMinutes(): number {
  const raw = Number(import.meta.env.VITE_PATIENT_IDLE_MINUTES);
  return Number.isFinite(raw) && raw > 0 ? raw : 10;
}

export interface PatientIdle { warning: boolean; secondsLeft: number; stay(): void }

export function usePatientIdle(enabled: boolean, minutes: number, onIdle: () => void): PatientIdle {
  const cb = useRef(onIdle);
  cb.current = onIdle;
  const last = useRef(Date.now());
  const [warning, setWarning] = useState(false);
  const [secondsLeft, setSecondsLeft] = useState(60);
  const stay = useCallback(() => { last.current = Date.now(); setWarning(false); }, []);
  useEffect(() => {
    if (!enabled) return undefined;
    last.current = Date.now();
    const onActivity = () => { last.current = Date.now(); setWarning(false); };
    for (const name of PATIENT_ACTIVITY) window.addEventListener(name, onActivity, { capture: true, passive: true });
    const timer = window.setInterval(() => {
      const left = minutes * 60_000 - (Date.now() - last.current);
      if (left <= 0) { cb.current(); return; }
      if (left <= WARN_MS) { setWarning(true); setSecondsLeft(Math.ceil(left / 1000)); }
    }, 1000);
    return () => {
      window.clearInterval(timer);
      for (const name of PATIENT_ACTIVITY) window.removeEventListener(name, onActivity, { capture: true });
    };
  }, [enabled, minutes]);
  return { warning, secondsLeft, stay };
}
