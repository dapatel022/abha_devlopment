/**
 * One Idempotency-Key per INTENT (web review r1, Y-3 / API-2). The same body sent again after a network failure, a
 * time-out or a 5xx (the answer was lost — the write may have happened) reuses the key, so the server replays its
 * stored answer instead of acting twice. After a SUCCESS, or a definite refusal (4xx), the intent is over: the same body
 * pressed again is a NEW act and gets a new key — otherwise a second, deliberate invite or TDS hold would be silently
 * replayed by the server (no text sent, nothing created). Every create form uses this helper.
 * Web review r3 (API3-6): a body whose answer was LOST keeps its key until a known answer for THAT body — so after an
 * edit was refused, restoring the lost body exactly goes under its first key again (a landed write is replayed).
 */
import { useMemo, useRef } from 'react';
import { newIdempotencyKey } from '../api/client';
import { asApiError } from './useWrite';

export interface IntentKey {
  /** The key for this body: the pending intent's key when the body is the same, else a new one. */
  keyFor(body: unknown): string;
  /** After an answer: a success or a definite refusal ends the intent; a lost answer (network, time-out, 5xx) keeps it. */
  settle(error?: unknown): void;
  /** keyFor + send + settle in one. */
  run<T>(body: unknown, send: (key: string) => Promise<T>): Promise<T>;
}

/** Whether the server's answer is known (a success or a 4xx refusal) — the intent cannot have half-happened. */
export function answerKnown(error: unknown): boolean {
  const e = asApiError(error);
  return e.status >= 400 && e.status < 500;
}

export function useIntentKey(): IntentKey {
  const ref = useRef<{ body: string; key: string } | null>(null);
  // API3-6: every body whose answer was lost, with its key (memory only; gone with the form).
  const lost = useRef(new Map<string, string>());
  return useMemo<IntentKey>(() => {
    const keyFor = (body: unknown) => {
      const text = JSON.stringify(body);
      const kept = lost.current.get(text);
      if (kept) { ref.current = { body: text, key: kept }; return kept; }
      if (!ref.current || ref.current.body !== text) ref.current = { body: text, key: newIdempotencyKey() };
      return ref.current.key;
    };
    const settle = (error?: unknown) => {
      const pending = ref.current;
      if (error === undefined || answerKnown(error)) {
        if (pending) lost.current.delete(pending.body);
        ref.current = null;
      } else if (pending) {
        lost.current.set(pending.body, pending.key);
      }
    };
    return {
      keyFor,
      settle,
      async run<T>(body: unknown, send: (key: string) => Promise<T>): Promise<T> {
        const key = keyFor(body);
        try {
          const out = await send(key);
          settle();
          return out;
        } catch (e) {
          settle(e);
          throw e;
        }
      },
    };
  }, []);
}
