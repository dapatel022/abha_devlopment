/**
 * Idle sign-out in the browser (WD-4, OD-W2): 15 minutes without a pointer, key, touch or scroll signs the person out;
 * a warning comes 60 seconds before. Every activity is also stored (`touchActivity`) so a tab restored later is judged
 * by it (W-2). The server keeps its own 30-minute limit, and a critical alert keeps escalating on the server whatever
 * the browser does (the warning says so when one is open).
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { touchActivity } from './session';

export const ACTIVITY_EVENTS = ['pointerdown', 'keydown', 'touchstart', 'scroll', 'wheel'] as const;

export interface IdleState {
  warning: boolean;
  secondsLeft: number;
  stay(): void;
}

export function useIdleSignOut({ minutes = 15, warnSeconds = 60, onSignOut, enabled = true }: {
  minutes?: number; warnSeconds?: number; onSignOut: () => void; enabled?: boolean;
}): IdleState {
  const lastActivity = useRef(Date.now());
  const [warning, setWarning] = useState(false);
  const [secondsLeft, setSecondsLeft] = useState(warnSeconds);
  const signOutRef = useRef(onSignOut);
  signOutRef.current = onSignOut;

  const noteActivity = useCallback(() => {
    lastActivity.current = Date.now();
    touchActivity(lastActivity.current);
    setWarning(false);
  }, []);

  useEffect(() => {
    if (!enabled) return undefined;
    lastActivity.current = Date.now();
    const limit = minutes * 60_000;
    const tick = setInterval(() => {
      const left = limit - (Date.now() - lastActivity.current);
      if (left <= 0) {
        clearInterval(tick);
        signOutRef.current();
        return;
      }
      if (left <= warnSeconds * 1000) {
        setWarning(true);
        setSecondsLeft(Math.ceil(left / 1000));
      }
    }, 1000);
    const onActivity = () => noteActivity();
    for (const name of ACTIVITY_EVENTS) window.addEventListener(name, onActivity, { passive: true, capture: true });
    return () => {
      clearInterval(tick);
      for (const name of ACTIVITY_EVENTS) window.removeEventListener(name, onActivity, { capture: true });
    };
  }, [minutes, warnSeconds, enabled, noteActivity]);

  return { warning, secondsLeft, stay: noteActivity };
}
