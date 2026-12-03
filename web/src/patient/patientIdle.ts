/**
 * Shared family phones (OD-W9): once results are on screen, the visit ends after `minutes` without use
 * (`VITE_PATIENT_IDLE_MINUTES`, default 10). Activity = pointer, key, touch, scroll. No timer runs while disabled.
 */
import { useEffect, useRef } from 'react';

const ACTIVITY = ['pointerdown', 'keydown', 'touchstart', 'scroll', 'wheel'] as const;

export function patientIdleMinutes(): number {
  const raw = Number(import.meta.env.VITE_PATIENT_IDLE_MINUTES);
  return Number.isFinite(raw) && raw > 0 ? raw : 10;
}

export function usePatientIdle(enabled: boolean, minutes: number, onIdle: () => void): void {
  const cb = useRef(onIdle);
  cb.current = onIdle;
  useEffect(() => {
    if (!enabled) return undefined;
    let last = Date.now();
    const onActivity = () => { last = Date.now(); };
    for (const name of ACTIVITY) window.addEventListener(name, onActivity, { capture: true, passive: true });
    const timer = window.setInterval(() => {
      if (Date.now() - last >= minutes * 60_000) cb.current();
    }, 1000);
    return () => {
      window.clearInterval(timer);
      for (const name of ACTIVITY) window.removeEventListener(name, onActivity, { capture: true });
    };
  }, [enabled, minutes]);
}
