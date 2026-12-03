import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { api, setCredentialSource } from './client';
import { ApiError } from './errors';
import { apiPath, isUuid, withQuery } from './path';

const UUID = '1ab00000-0000-4000-8000-0000000000a1';

async function caught(p: Promise<unknown>): Promise<ApiError> {
  try { await p; } catch (e) { if (e instanceof ApiError) return e; throw e; }
  throw new Error('expected a rejection');
}

describe('apiPath (web review r1, Y-13)', () => {
  test('encodes_each_value_and_keeps_the_literal_parts', () => {
    expect(apiPath`/api/v1/admin/members/${UUID}/suspend`).toBe(`/api/v1/admin/members/${UUID}/suspend`);
    expect(apiPath`/api/v1/admin/catalogue/tests/${'HBA1C'}/retire`).toBe('/api/v1/admin/catalogue/tests/HBA1C/retire');
  });

  test.each([
    ['dot-dot', '..'],
    ['dot', '.'],
    ['traversal', `../../members/${UUID}/unsuspend#`],
    ['slash', 'a/b'],
    ['query', 'a?b=1'],
    ['fragment', 'a#b'],
    ['percent', '%2e%2e'],
    ['control', 'a\u0000b'],
    ['empty', ''],
    ['space', 'a b'],
    ['backslash', 'a\\b'],
  ])('refuses_a_%s_value_before_any_request', (_name, value) => {
    // kills: a helper that only runs encodeURIComponent ('..' stays '..').
    expect(() => apiPath`/api/v1/admin/billing/payments/${value}/reverse`).toThrow(ApiError);
  });

  test('with_query_encodes_parameters_and_drops_empty_ones', () => {
    expect(withQuery('/api/v1/orders', { critical: true, limit: 50, offset: 0, name: 'a&b=c', skip: undefined, none: null }))
      .toBe('/api/v1/orders?critical=true&limit=50&offset=0&name=a%26b%3Dc');
    expect(withQuery('/api/v1/orders', {})).toBe('/api/v1/orders');
  });

  test('is_uuid', () => {
    expect(isUuid(UUID)).toBe(true);
    expect(isUuid(` ${UUID}`)).toBe(false);
    expect(isUuid('../x')).toBe(false);
  });
});

describe('api() path guard (web review r1, SEC-1)', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200 })));
    setCredentialSource({ session: () => ({ token: 'ons_t', membershipId: null }), patient: () => null });
  });
  afterEach(() => { vi.unstubAllGlobals(); });

  test.each([
    '/api/v1/admin/billing/payments/../../members/x/unsuspend#/reverse',
    '/api/v1/admin/billing/payments/./x/reverse',
    '/api/v1/admin/billing/payments/%2e%2e/x',
    '/api/v1/admin/billing/payments/%2E%2E/x',
    '/api/v1/admin/x#y',
    '/api/v1/admin/x\\y',
    '/api/v1/admin/x\ny',
    '/api/v1/admin//members',
  ])('api_refuses_dot_segments_and_fragments %s', async (path) => {
    // kills: the guard removed (the browser would resolve the dots to another operator route).
    const err = await caught(api('POST', path as `/api/v1/${string}`));
    expect(err.code).toBe('BAD_PATH');
    expect(vi.mocked(fetch)).not.toHaveBeenCalled();
  });

  test('a_query_string_is_allowed', async () => {
    await api('GET', '/api/v1/orders?critical=true&limit=1');
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(1);
  });
});
