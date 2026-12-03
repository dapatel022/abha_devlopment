/** Web review round 1 — session and sign-in findings (SEC-9, SEC-10, SEC-13 / API-10). */
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../api/types';
import { DOCTOR_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json, refusal, type SignedOut } from '../test/server';
import { safeNext } from './next';

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });
const OLD = 'ons_test_token';

describe('safeNext (SEC-10)', () => {
  test('next_refuses_invite_and_claim_tokens', () => {
    // kills: a texted link's token carried into ?next= (history, address bar).
    expect(safeNext('/join/oni_AAAAAAAAAAAAAAAAAAAAAAAA')).toBe('/');
    expect(safeNext('/claim-key/oni_AAAAAAAAAAAAAAAAAAAAAAAA')).toBe('/');
    expect(safeNext('%2Fjoin%2Foni_AAAAAAAAAAAAAAAAAAAAAAAA')).toBe('/');
    expect(safeNext('/join')).toBe('/join');
  });
});

describe('public links and a stale dashboard session (SEC-10)', () => {
  test('a_session_401_on_join_does_not_put_the_token_in_next', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({
      'GET /api/v1/auth/me': () => refusal(401, 'INVALID_SESSION', 'Session missing'),
      'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut),
      'GET /api/v1/public/invites/oni_AAAAAAAAAAAAAAAAAAAAAAAA': () => refusal(404, 'INVITE_NOT_FOUND', 'gone'),
    });
    const { router } = renderAt('/join/oni_AAAAAAAAAAAAAAAAAAAAAAAA');
    await screen.findByRole('heading', { level: 1 });
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    const where = `${router.state.location.pathname}${router.state.location.search}`;
    expect(where).not.toContain('oni_');
    expect(router.state.location.pathname).not.toBe('/sign-in');
  });
});

describe('the server is told when a session is dropped (SEC-13, API-10)', () => {
  test('membership_not_yours_signs_out_on_the_server', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    const server = fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'GET /api/v1/orders': () => refusal(403, 'MEMBERSHIP_NOT_YOURS', 'You do not hold this membership'),
      'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut),
    });
    const { router } = renderAt('/orders');
    await waitFor(() => expect(router.state.location.pathname).toBe('/sign-in'));
    const outs = server.called('POST /api/v1/auth/sign-out');
    expect(outs).toHaveLength(1);
    expect(outs[0]!.headers.get('Authorization')).toBe(`Bearer ${OLD}`);
  });

  test('a_new_sign_in_in_a_tab_signs_the_old_session_out', async () => {
    const user = userEvent.setup();
    storeSession({ membershipId: DOCTOR_M.id });
    const server = fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'POST /api/v1/auth/otp/request': () => json(202, { challenge_id: 'c1',
        expires_in_seconds: 300 } satisfies Schemas['OtpRequested']),
      'POST /api/v1/auth/otp/verify': () => json(200, { session_token: 'ons_new_token', expires_at:
        new Date(Date.now() + 3_600_000).toISOString(), ...me([DOCTOR_M]) } satisfies Schemas['SignedIn']),
      'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut),
      'GET /api/v1/orders': () => json(200, { items: [], total: 0, limit: 50, offset: 0 } satisfies Schemas['OrderPage']),
    });
    renderAt('/sign-in');
    await user.type(await screen.findByLabelText(/Mobile number/), '9812340401');
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    await user.type(await screen.findByLabelText(/6-digit code/), '123456');
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() => expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(1));
    expect(server.called('POST /api/v1/auth/sign-out')[0]!.headers.get('Authorization')).toBe(`Bearer ${OLD}`);
    expect(JSON.parse(sessionStorage.getItem('ons.session') ?? '{}').token).toBe('ons_new_token');
  });
});

describe('a page restored from the back/forward cache (SEC-9)', () => {
  test('pageshow_persisted_signs_out_in_the_same_tick', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'GET /api/v1/orders': () => json(200, { items: [], total: 0, limit: 50, offset: 0 } satisfies Schemas['OrderPage']),
      'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut),
    });
    const { router } = renderAt('/orders');
    expect(await screen.findByRole('heading', { name: 'Orders' })).toBeInTheDocument();
    const event = new Event('pageshow');
    Object.defineProperty(event, 'persisted', { value: true });
    act(() => { window.dispatchEvent(event); });
    expect(sessionStorage.getItem('ons.session')).toBeNull();
    await waitFor(() => expect(router.state.location.pathname).toBe('/sign-in'));
  });
});
