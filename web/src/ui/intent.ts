/**
 * One Idempotency-Key per INTENT (web review r1, Y-3 / API-2). The same body sent again after a network failure, a
 * time-out or a 5xx (the answer was lost — the write may have happened) reuses the key, so the server replays its
 * stored answer instead of acting twice. After a SUCCESS, or a definite refusal (4xx), the intent is over: the same body
 * pressed again is a NEW act and gets a new key — otherwise a second, deliberate invite or TDS hold would be silently
 * replayed by the server (no text sent, nothing created). Every create form uses this helper.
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
  return useMemo<IntentKey>(() => {
    const keyFor = (body: unknown) => {
      const text = JSON.stringify(body);
      if (!ref.current || ref.current.body !== text) ref.current = { body: text, key: newIdempotencyKey() };
      return ref.current.key;
    };
    const settle = (error?: unknown) => {
      if (error === undefined || answerKnown(error)) ref.current = null;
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
