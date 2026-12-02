/**
 * Background reads — ONLY the patient-free, unaudited count and sequence routes (B3, B7; WD-9). A results read or
 * the audited order list can never be polled: the type admits only these routes and the run-time check refuses
 * anything else (the template type would let a slash slip into the id).
 * Paused while the tab is hidden; doubling back-off on errors up to 5 minutes; stops for good on 401/403/404.
 */
import { useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import { ApiError } from '../api/errors';

export type BackgroundRoute = '/api/v1/orders/alert-counts' | '/api/v1/lab/orders/alert-counts'
  | `/api/v1/orders/${string}/seq` | `/api/v1/lab/orders/${string}/seq`;

const BACKGROUND = /^\/api\/v1\/(?:(?:lab\/)?orders\/alert-counts|(?:lab\/)?orders\/[0-9a-fA-F-]{36}\/seq)$/;
const MAX_BACKOFF_MS = 300_000;
const STOP_ON = new Set([401, 403, 404]);

export function isBackgroundRoute(path: string): path is BackgroundRoute {
  return BACKGROUND.test(path);
}

export function usePoll<T>(path: BackgroundRoute, everyMs: number, { enabled }: { enabled: boolean }):
  { data?: T; stopped: boolean } {
  if (!isBackgroundRoute(path)) throw new Error(`usePoll: ${String(path).slice(0, 40)} is not a background route`);
  const [data, setData] = useState<T | undefined>(undefined);
  const [stopped, setStopped] = useState(false);
  const stoppedRef = useRef(false);

  useEffect(() => {
    if (!enabled || stoppedRef.current) return undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | undefined;
    let delay = everyMs;
    let alive = true;

    const schedule = (ms: number) => {
      clearTimeout(timer);
      timer = setTimeout(run, ms);
    };
    async function run() {
      if (!alive || document.visibilityState === 'hidden') return;
      controller = new AbortController();
      try {
        const answer = await api<T>('GET', path, { signal: controller.signal });
        if (!alive) return;
        setData(answer);
        delay = everyMs;
        schedule(delay);
      } catch (e) {
        if (!alive) return;
        if (e instanceof ApiError && STOP_ON.has(e.status)) {
          stoppedRef.current = true;
          setStopped(true);
          return;
        }
        delay = Math.min(delay * 2, MAX_BACKOFF_MS);
        schedule(delay);
      }
    }
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') clearTimeout(timer);
      else schedule(0);
    };
    document.addEventListener('visibilitychange', onVisibility);
    schedule(0);
    return () => {
      alive = false;
      clearTimeout(timer);
      controller?.abort();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [path, everyMs, enabled]);

  return data === undefined ? { stopped } : { data, stopped };
}
