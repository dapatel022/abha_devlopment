import { renderHook } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { ApiError } from '../api/errors';
import { useIntentKey } from './intent';

const BODY = { name: 'Lab key' };

describe('useIntentKey (web review r1, Y-3)', () => {
  test('a_retry_after_a_network_failure_or_timeout_or_5xx_keeps_the_key', async () => {
    const { result } = renderHook(() => useIntentKey());
    const seen: string[] = [];
    for (const failure of [new ApiError(0, 'NETWORK_ERROR', 'x', null), new ApiError(0, 'TIMEOUT', 'x', null),
      new ApiError(503, 'HTTP_ERROR', 'x', null)]) {
      await result.current.run(BODY, async (key) => { seen.push(key); throw failure; }).catch(() => undefined);
    }
    await result.current.run(BODY, async (key) => { seen.push(key); });
    expect(new Set(seen).size).toBe(1);
  });

  test('a_success_ends_the_intent_so_the_same_body_again_is_a_new_act', async () => {
    const { result } = renderHook(() => useIntentKey());
    const seen: string[] = [];
    await result.current.run(BODY, async (key) => { seen.push(key); });
    await result.current.run(BODY, async (key) => { seen.push(key); });
    // kills: the key kept after a success (a second identical invite silently replayed).
    expect(seen[0]).not.toBe(seen[1]);
  });

  test('a_definite_refusal_ends_the_intent', async () => {
    const { result } = renderHook(() => useIntentKey());
    const seen: string[] = [];
    await result.current.run(BODY, async (key) => { seen.push(key); throw new ApiError(422, 'VALIDATION_ERROR', 'x', null); })
      .catch(() => undefined);
    await result.current.run(BODY, async (key) => { seen.push(key); });
    expect(seen[0]).not.toBe(seen[1]);
  });

  test('a_different_body_is_a_new_intent', async () => {
    const { result } = renderHook(() => useIntentKey());
    const seen: string[] = [];
    await result.current.run(BODY, async (key) => { seen.push(key); throw new ApiError(0, 'TIMEOUT', 'x', null); })
      .catch(() => undefined);
    await result.current.run({ name: 'Other' }, async (key) => { seen.push(key); });
    expect(seen[0]).not.toBe(seen[1]);
  });
});
