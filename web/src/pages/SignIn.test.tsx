import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../api/types';
import { DOCTOR_M, LSTAFF_M, USER } from '../test/people';
import { expectNoAxeViolations } from '../test/axe';
import { renderAt } from '../test/render';
import { fakeServer, json, refusal } from '../test/server';
import { indianMobile } from './SignIn';

afterEach(() => { vi.unstubAllGlobals(); });

const CHALLENGE = '0c0c0c0c-0000-4000-8000-000000000001';
const signedIn = (memberships: Schemas['MembershipOut'][], pending: Schemas['MembershipOut'][] = []): Schemas['SignedIn'] => ({ session_token: 'ons_new_session_token',
  expires_at: new Date(Date.now() + 12 * 3_600_000).toISOString(), user: USER, memberships, pending_memberships: pending });

async function signInWith(user: ReturnType<typeof userEvent.setup>, phone = '98765 43210', code = '123456') {
  await user.type(await screen.findByLabelText(/Mobile number/), phone);
  await user.click(screen.getByRole('button', { name: 'Send code' }));
  await user.type(await screen.findByLabelText(/6-digit code/), code);
  await user.click(screen.getByRole('button', { name: 'Sign in' }));
}

describe('sign-in', () => {
  test('sign_in_by_phone_then_code', async () => {
    const user = userEvent.setup();
    const server = fakeServer({
      'POST /api/v1/auth/otp/request': () => json(202, { challenge_id: CHALLENGE,
        expires_in_seconds: 300 } satisfies Schemas['OtpRequested']),
      'POST /api/v1/auth/otp/verify': () => json(200, signedIn([DOCTOR_M])),
    });
    const { router } = renderAt('/sign-in');
    await signInWith(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/orders'));
    expect(server.called('POST /api/v1/auth/otp/request')[0]!.body).toEqual({ phone: '9876543210' });
    const verify = server.called('POST /api/v1/auth/otp/verify')[0]!;
    expect(verify.body).toEqual({ challenge_id: CHALLENGE, code: '123456' });
    expect(verify.headers.has('Authorization')).toBe(false);
    const stored = JSON.parse(sessionStorage.getItem('ons.session')!);
    expect(stored.token).toBe('ons_new_session_token');
    expect(stored.membershipId).toBe(DOCTOR_M.id);           // one_membership_is_used_without_asking
    expect(localStorage.length).toBe(0);                     // never localStorage
    expect(await screen.findByRole('heading', { name: 'Orders' })).toBeInTheDocument();
  });

  test('one_membership_is_used_without_asking', async () => {
    const user = userEvent.setup();
    fakeServer({
      'POST /api/v1/auth/otp/request': () => json(202, { challenge_id: CHALLENGE,
        expires_in_seconds: 300 } satisfies Schemas['OtpRequested']),
      'POST /api/v1/auth/otp/verify': () => json(200, signedIn([LSTAFF_M])),
    });
    const { router } = renderAt('/sign-in?next=%2Flab%2Fcounter');
    await signInWith(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/lab/counter'));   // the safe `next` is kept
  });

  test('a_wrong_code_says_so_at_the_code_field', async () => {
    const user = userEvent.setup();
    fakeServer({
      'POST /api/v1/auth/otp/request': () => json(202, { challenge_id: CHALLENGE,
        expires_in_seconds: 300 } satisfies Schemas['OtpRequested']),
      'POST /api/v1/auth/otp/verify': () => refusal(401, 'OTP_INVALID', 'The code is wrong or has expired'),
    });
    renderAt('/sign-in');
    await signInWith(user);
    expect(await screen.findByText('The code is wrong or has expired')).toBeInTheDocument();
    expect(screen.getByLabelText(/6-digit code/)).toHaveAttribute('aria-invalid', 'true');
    expect(sessionStorage.getItem('ons.session')).toBeNull();
  });

  test('email_sign_in_says_only_a_confirmed_email_works', async () => {
    const user = userEvent.setup();
    const server = fakeServer({
      'POST /api/v1/auth/otp/request': () => json(202, { challenge_id: CHALLENGE,
        expires_in_seconds: 300 } satisfies Schemas['OtpRequested']),
    });
    renderAt('/sign-in');
    await user.click(await screen.findByRole('button', { name: 'Sign in with email instead' }));
    const email = screen.getByLabelText(/Email address/);
    expect(email).toHaveAccessibleDescription(/Only an email address you have already confirmed/);
    await user.type(email, 'asha@example.com');
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    await screen.findByLabelText(/6-digit code/);
    expect(server.called('POST /api/v1/auth/otp/request')[0]!.body).toEqual({ email: 'asha@example.com' });
  });

  test('rate_limited_request_says_try_later', async () => {
    const user = userEvent.setup();
    fakeServer({ 'POST /api/v1/auth/otp/request': () => refusal(429, 'TOO_MANY_OTP_REQUESTS', 'x') });
    renderAt('/sign-in');
    await user.type(await screen.findByLabelText(/Mobile number/), '9876543210');
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    expect(await screen.findByText(/try again later/i)).toBeInTheDocument();
  });

  test('a_phone_that_is_not_an_indian_mobile_is_refused_before_sending', async () => {
    const user = userEvent.setup();
    const server = fakeServer({});
    renderAt('/sign-in');
    await user.type(await screen.findByLabelText(/Mobile number/), '12345');
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    expect(await screen.findByText('Enter a 10-digit Indian mobile number.')).toBeInTheDocument();
    expect(server.calls).toHaveLength(0);
    expect(indianMobile('+91 98765-43210')).toBe('9876543210');
    expect(indianMobile('09876543210')).toBe('9876543210');
    expect(indianMobile('5876543210')).toBeNull();
  });

  test('several_memberships_ask_once_and_send_the_header', async () => {
    const user = userEvent.setup();
    const server = fakeServer({
      'POST /api/v1/auth/otp/request': () => json(202, { challenge_id: CHALLENGE,
        expires_in_seconds: 300 } satisfies Schemas['OtpRequested']),
      'POST /api/v1/auth/otp/verify': () => json(200, signedIn([DOCTOR_M, LSTAFF_M])),
      'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
    });
    const { router } = renderAt('/sign-in');
    await signInWith(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/choose'));
    await user.click(await screen.findByRole('button', { name: /City Lab/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/lab/orders'));
    expect(JSON.parse(sessionStorage.getItem('ons.session')!).membershipId).toBe(LSTAFF_M.id);
    // From now on every session call says which membership it acts for.
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    const out = server.called('POST /api/v1/auth/sign-out')[0]!;
    expect(out.headers.get('X-Membership-Id')).toBe(LSTAFF_M.id);
  });

  test('pending_memberships_listed_and_sign_in_never_accepts', async () => {
    const user = userEvent.setup();
    const server = fakeServer({
      'POST /api/v1/auth/otp/request': () => json(202, { challenge_id: CHALLENGE,
        expires_in_seconds: 300 } satisfies Schemas['OtpRequested']),
      'POST /api/v1/auth/otp/verify': () => json(200, signedIn([], [LSTAFF_M])),
    });
    const { router } = renderAt('/sign-in');
    await signInWith(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/account'));
    expect(await screen.findByRole('heading', { name: 'Waiting for your answer' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Accept' })).toBeInTheDocument();
    expect(server.calls.filter((c) => c.path.includes('pending-memberships'))).toHaveLength(0);
  });

  test('sign_in_page_is_axe_clean', async () => {
    fakeServer({});
    const { container } = renderAt('/sign-in');
    await screen.findByLabelText(/Mobile number/);
    await expectNoAxeViolations(container);
  });
});
