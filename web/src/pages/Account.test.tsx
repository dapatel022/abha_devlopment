import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../api/types';
import { expectNoAxeViolations } from '../test/axe';
import { DOCTOR_M, LSTAFF_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json, type MembershipDeclined, type SignedOut } from '../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

describe('account', () => {
  test('accept_and_decline_call_their_routes', async () => {
    const user = userEvent.setup();
    const other = { ...LSTAFF_M, id: '1ab50000-0000-4000-8000-0000000000ff', legal_name: 'Hill Lab' };
    let current = me([DOCTOR_M], [LSTAFF_M, other]);
    storeSession({ membershipId: DOCTOR_M.id });
    const server = fakeServer({
      'GET /api/v1/auth/me': () => json(200, current),
      [`POST /api/v1/auth/pending-memberships/${LSTAFF_M.id}/accept`]: () => {
        current = me([DOCTOR_M, LSTAFF_M], [other]);
        return json(200, LSTAFF_M);
      },
      [`POST /api/v1/auth/pending-memberships/${other.id}/decline`]: () => {
        current = me([DOCTOR_M, LSTAFF_M], []);
        return json(200, { id: other.id, declined_at: '2026-12-03T08:35:00Z' } satisfies MembershipDeclined);
      },
    });
    renderAt('/account');
    const accept = await screen.findAllByRole('button', { name: 'Accept' });
    await user.click(accept[0]!);
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Accept' })).toHaveLength(1));
    await user.click(screen.getByRole('button', { name: 'Decline' }));
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Waiting for your answer' })).toBeNull());
    expect(server.called(`POST /api/v1/auth/pending-memberships/${LSTAFF_M.id}/accept`)).toHaveLength(1);
    expect(server.called(`POST /api/v1/auth/pending-memberships/${other.id}/decline`)).toHaveLength(1);
  });

  test('email_confirmation_request_then_code_shows_the_mask', async () => {
    const user = userEvent.setup();
    storeSession({ membershipId: DOCTOR_M.id });
    const server = fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'POST /api/v1/auth/email/confirmation-request': () => json(202,
        { challenge_id: '0c0c0c0c-0000-4000-8000-000000000009', expires_in_seconds: 600 } satisfies Schemas['OtpRequested']),
      'POST /api/v1/auth/email/confirm': () => json(200, { email_mask: 'a***@example.com',
        confirmed: true } satisfies Schemas['EmailConfirmed']),
    });
    renderAt('/account');
    await user.type(await screen.findByLabelText(/Email address/), 'asha@example.com');
    await user.click(screen.getByRole('button', { name: 'Send a code to this email' }));
    await user.type(await screen.findByLabelText(/6-digit code/), '654321');
    await user.click(screen.getByRole('button', { name: 'Confirm email' }));
    expect(await screen.findByText(/a\*\*\*@example\.com/)).toBeInTheDocument();
    expect(server.called('POST /api/v1/auth/email/confirmation-request')[0]!.body).toEqual({ email: 'asha@example.com' });
    expect(server.called('POST /api/v1/auth/email/confirm')[0]!.body).toEqual({
      challenge_id: '0c0c0c0c-0000-4000-8000-000000000009', code: '654321' });
  });

  test('sign_out_calls_the_api_and_clears_storage', async () => {
    const user = userEvent.setup();
    storeSession({ membershipId: DOCTOR_M.id });
    const server = fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut),
    });
    const { router } = renderAt('/account');
    await user.click(await screen.findAllByRole('button', { name: 'Sign out' }).then((b) => b[0]!));
    await waitFor(() => expect(router.state.location.pathname).toBe('/sign-in'));
    const call = server.called('POST /api/v1/auth/sign-out')[0]!;
    expect(call.headers.get('Authorization')).toBe('Bearer ons_test_token');
    expect(sessionStorage.length).toBe(0);
    expect(localStorage.length).toBe(0);
  });

  test('account_page_is_axe_clean', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M], [LSTAFF_M])) });
    const { container } = renderAt('/account');
    await screen.findByRole('heading', { name: 'Your account' });
    await expectNoAxeViolations(container);
  });
});
