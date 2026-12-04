/**
 * Web review r2 (API2-29): after a LOST answer (network failure, time-out, 5xx — the write may have happened), a press
 * with a CHANGED body would get a new Idempotency-Key and make a second object silently. This hook holds that press
 * once and returns what was sent first, so the form can say "We could not confirm whether … — check … before making it
 * again"; a second press sends the new body (a deliberate act). The same body again is a plain retry (useIntentKey
 * reuses its key) and is never held.
 */
import { useRef, useState } from 'react';
import { answerKnown } from './intent';

export function useLostAnswer<W>() {
  const lost = useRef<{ body: string; what: W } | null>(null);
  const warned = useRef(false);
  const [warning, setWarning] = useState<W | null>(null);
  return {
    warning,
    /** Whether this body may be sent now. A changed body after a lost answer is held once (the warning shows). */
    maySend(body: unknown): boolean {
      const text = JSON.stringify(body);
      if (lost.current && lost.current.body !== text && !warned.current) {
        warned.current = true;
        setWarning(lost.current.what);
        return false;
      }
      return true;
    },
    /** After the call: a lost answer remembers what was sent; a known answer (success or 4xx) forgets it. */
    settle(body: unknown, what: W, error?: unknown) {
      lost.current = error !== undefined && !answerKnown(error) ? { body: JSON.stringify(body), what } : null;
      warned.current = false;
      setWarning(null);
    },
  };
}
