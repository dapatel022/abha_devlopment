/**
 * One read per page open, and again only on an explicit reload() (WD-5). There is deliberately NO option to re-read
 * on window focus or on a timer: a clinic person's results read is their REVIEW and clears flags for everyone
 * (ruling E-7) — only a person's press may cause one. Background counts use usePoll's own narrow route list.
 */
import { useCallback, useEffect, useRef, useState, type DependencyList } from 'react';
import { ApiError, CLIENT_CODES } from '../api/errors';
import { TEXT } from '../text/en';

export interface ApiState<T> {
  state: 'loading' | 'error' | 'empty' | 'ready';
  data?: T;
  error?: ApiError;
  reload(): void;
}

function defaultEmpty(data: unknown): boolean {
  if (Array.isArray(data)) return data.length === 0;
  if (data && typeof data === 'object' && Array.isArray((data as { items?: unknown }).items)) {
    return (data as { items: unknown[] }).items.length === 0;
  }
  return data === null || data === undefined;
}

export function useApi<T>(load: (signal: AbortSignal) => Promise<T>, deps: DependencyList,
  opts: { isEmpty?: (data: T) => boolean } = {}): ApiState<T> {
  const loadRef = useRef(load);
  loadRef.current = load;
  const emptyRef = useRef(opts.isEmpty);
  emptyRef.current = opts.isEmpty;
  const [reloads, setReloads] = useState(0);
  const [result, setResult] = useState<Omit<ApiState<T>, 'reload'>>({ state: 'loading' });

  useEffect(() => {
    const controller = new AbortController();
    let current = true;
    setResult((r) => (r.state === 'loading' && !r.data ? r : { state: 'loading' }));
    // A loader that throws before its first await (e.g. apiPath refusing a bad id) fails like any read.
    let loading: Promise<T>;
    try { loading = loadRef.current(controller.signal); } catch (e) { loading = Promise.reject(e); }
    loading.then((data) => {
      if (!current) return;
      const empty = (emptyRef.current ?? defaultEmpty)(data);
      setResult({ state: empty ? 'empty' : 'ready', data });
    }, (e: unknown) => {
      if (!current) return;
      if (e instanceof ApiError && e.code === CLIENT_CODES.aborted) return;
      setResult({ state: 'error',
        error: e instanceof ApiError ? e : new ApiError(0, CLIENT_CODES.badResponse, TEXT.errors.server, null) });
    });
    return () => { current = false; controller.abort(); };
    // The caller's deps decide when to read again (plus an explicit reload).
  }, [...deps, reloads]);

  const reload = useCallback(() => setReloads((n) => n + 1), []);
  return { ...result, reload };
}
