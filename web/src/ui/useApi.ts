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
  /** Web review r3 (UX3-8): the data on screen is being read again (a reload of the SAME read, kept on screen). */
  refreshing?: boolean;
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
  opts: {
    isEmpty?: (data: T) => boolean;
    /**
     * Plan WEB D1, web review r2 Z-3 (DEFAULT true): on an explicit reload() of the SAME read (its deps unchanged), keep
     * showing the data already on screen until the new answer arrives, so the sections under StateView are not
     * unmounted (their "Saved." / refusal messages, open dialogs and typed drafts survive). Never across a deps change —
     * another record's data is never shown while the next loads. `false` only where a page relies on the remount.
     */
    keepOnReload?: boolean;
  } = {}): ApiState<T> {
  const loadRef = useRef(load);
  loadRef.current = load;
  const emptyRef = useRef(opts.isEmpty);
  emptyRef.current = opts.isEmpty;
  const [reloads, setReloads] = useState(0);
  const [result, setResult] = useState<Omit<ApiState<T>, 'reload'>>({ state: 'loading' });
  const keepRef = useRef(opts.keepOnReload ?? true);
  keepRef.current = opts.keepOnReload ?? true;
  const lastDeps = useRef<DependencyList | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let current = true;
    const sameRead = lastDeps.current !== null && lastDeps.current.length === deps.length
      && deps.every((d, i) => Object.is(d, lastDeps.current![i]));
    lastDeps.current = deps;
    setResult((r) => {
      if (keepRef.current && sameRead && (r.state === 'ready' || r.state === 'empty')) return { ...r, refreshing: true };
      return r.state === 'loading' && !r.data ? r : { state: 'loading' };
    });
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
