/**
 * While a person is ACTIVE, tell the server at most every 5 minutes (WD-4, W-4): an ordinary `GET /auth/me`, so a
 * doctor reading one page for 35 minutes is not signed out by the server's 30-minute idle rule (B4). There is no
 * timer: without activity nothing is sent, so an abandoned screen is never held open. Background count routes never
 * keep a session alive (decided by ROUTE on the server), so they cannot do this job.
 */
import { useEffect, useRef } from 'react';
import { api } from '../api/client';
import { ACTIVITY_EVENTS } from './idle';

export function useKeepAlive({ everyMs = 300_000, enabled = true }: { everyMs?: number; enabled?: boolean } = {}): void {
  const last = useRef(Date.now());
  useEffect(() => {
    if (!enabled) return undefined;
    last.current = Date.now();
    const onActivity = () => {
      const now = Date.now();
      if (now - last.current < everyMs) return;
      last.current = now;
      void api('GET', '/api/v1/auth/me').catch(() => undefined);   // a 401 signs out through the client's listener
    };
    for (const name of ACTIVITY_EVENTS) window.addEventListener(name, onActivity, { passive: true, capture: true });
    return () => {
      for (const name of ACTIVITY_EVENTS) window.removeEventListener(name, onActivity, { capture: true });
    };
  }, [everyMs, enabled]);
}
