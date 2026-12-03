/**
 * One write at a time per form: a second press while the first is pending does nothing (the button is also
 * disabled), so a double click never sends twice. The failure is kept for the form to show.
 */
import { useCallback, useRef, useState } from 'react';
import { ApiError, CLIENT_CODES, kindOf } from '../api/errors';
import { TEXT } from '../text/en';

export function asApiError(e: unknown): ApiError {
  return e instanceof ApiError ? e : new ApiError(0, CLIENT_CODES.badResponse, TEXT.errors.server, null);
}

/** What to tell a person about a failed call: our words for network/server trouble, the API's words otherwise. */
export function messageOf(e: ApiError): string {
  const kind = kindOf(e);
  if (kind === 'network') return e.code === CLIENT_CODES.timeout ? TEXT.errors.timeout : TEXT.state.network;
  if (kind === 'server') return TEXT.state.server;
  return e.message;
}

export function useWrite() {
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const run = useCallback(async <T,>(write: () => Promise<T>): Promise<T | undefined> => {
    if (pending.current) return undefined;
    pending.current = true;
    setBusy(true);
    setError(null);
    try {
      return await write();
    } catch (e) {
      setError(asApiError(e));
      return undefined;
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }, []);
  return { busy, error, setError, run };
}
