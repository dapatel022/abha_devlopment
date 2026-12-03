import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { setCredentialSource } from '../api/client';
import { fakeServer, json, type SignedOut } from '../test/server';
import { safeNext } from './next';
import { restoreOrDiscard } from './restore';
import { SESSION_KEY, sessionStore, touchActivity } from './session';

const NOW = Date.parse('2026-12-03T08:35:00Z');
const stored = (over: Record<string, unknown> = {}) => sessionStore.save({ token: 'ons_stored', membershipId: 'm1',
  expiresAt: '2026-12-03T20:00:00Z', lastActivityAt: NOW, ...over } as Parameters<typeof sessionStore.save>[0]);

beforeEach(() => {
  setCredentialSource({ session: () => { const s = sessionStore.read(); return s ? { token: s.token, membershipId: s.membershipId } : null; },
    patient: () => null });
});
afterEach(() => { vi.unstubAllGlobals(); });

describe('session store', () => {
  test('stores_only_in_session_storage', () => {
    stored();
    expect(JSON.parse(sessionStorage.getItem(SESSION_KEY)!)).toEqual({ token: 'ons_stored', membershipId: 'm1',
      expiresAt: '2026-12-03T20:00:00Z', lastActivityAt: NOW });
    expect(localStorage.length).toBe(0);
    expect(document.cookie).toBe('');
  });

  test('a_damaged_entry_is_no_session', () => {
    sessionStorage.setItem(SESSION_KEY, '{"token": 5}');
    expect(sessionStore.read()).toBeNull();
    sessionStorage.setItem(SESSION_KEY, 'not json');
    expect(sessionStore.read()).toBeNull();
  });

  test('activity_is_written_at_most_every_30_seconds', () => {
    stored();
    touchActivity(NOW + 29_000);
    expect(sessionStore.read()!.lastActivityAt).toBe(NOW);
    touchActivity(NOW + 30_000);
    expect(sessionStore.read()!.lastActivityAt).toBe(NOW + 30_000);
  });
});

describe('restoreOrDiscard', () => {
  test('restored_tab_after_idle_limit_signs_out', async () => {
    // kills: trusting any stored token
    const server = fakeServer({ 'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut) });
    stored({ lastActivityAt: NOW - 16 * 60_000 });
    expect(restoreOrDiscard(NOW, 15, 'navigate')).toBe('discarded');
    expect(sessionStore.read()).toBeNull();
    await Promise.resolve();
    const [call] = server.called('POST /api/v1/auth/sign-out');
    expect(call?.headers.get('Authorization')).toBe('Bearer ons_stored');   // the server forgets it too
  });

  test('back_forward_restore_signs_out', () => {
    // kills: ignoring the navigation type
    const server = fakeServer({ 'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut) });
    stored({ lastActivityAt: NOW - 60_000 });
    expect(restoreOrDiscard(NOW, 15, 'back_forward')).toBe('discarded');
    expect(sessionStore.read()).toBeNull();
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(1);
  });

  test('reload_within_the_limit_stays_signed_in', () => {
    const server = fakeServer({});
    stored({ lastActivityAt: NOW - 14 * 60_000 });
    expect(restoreOrDiscard(NOW, 15, 'reload')).toBe('live');
    expect(restoreOrDiscard(NOW, 15, 'navigate')).toBe('live');
    expect(sessionStore.read()?.token).toBe('ons_stored');
    expect(server.calls).toHaveLength(0);
  });

  test('an_expired_session_is_discarded', () => {
    fakeServer({ 'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut) });
    stored({ expiresAt: '2026-12-03T08:00:00Z' });
    expect(restoreOrDiscard(NOW, 15, 'reload')).toBe('discarded');
  });

  test('no_stored_session_is_simply_signed_out', () => {
    const server = fakeServer({});
    expect(restoreOrDiscard(NOW, 15, 'navigate')).toBe('discarded');
    expect(server.calls).toHaveLength(0);
  });
});

describe('safeNext', () => {
  test('next_accepts_only_internal_paths', () => {
    // kills: a startsWith('/') check
    for (const bad of ['//evil.example', '/\\evil', '%2F%2Fevil', '/%2F%2Fevil', 'https://x', 'javascript:alert(1)',
      '/o#onp_x', '/o', '/o/new?x=1', '/orders#x', '\\\\evil', '/%5Cevil', '', null, undefined, '/orders\n']) {
      expect(safeNext(bad as string)).toBe('/');
    }
    expect(safeNext('/orders/3f1e2d3c-0000-4000-8000-000000000001')).toBe('/orders/3f1e2d3c-0000-4000-8000-000000000001');
    expect(safeNext('/lab/orders?status=SENT')).toBe('/lab/orders?status=SENT');
    expect(safeNext('/operator/review')).toBe('/operator/review');
  });
});
