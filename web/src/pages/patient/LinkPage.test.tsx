import { act, cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { CHALLENGE, LINK, LINK2, MASK, PSESSION, arriveWithLink, patientOrder, storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });

function door(over: Record<string, Parameters<typeof fakeServer>[0][string]> = {}) {
  return fakeServer({
    'POST /api/v1/patient-links/peek': () => json(200, { phone_mask: MASK,
      expires_at: '2026-12-05T08:35:00Z' } satisfies Schemas['LinkPeek']),
    'POST /api/v1/patient-links/otp': () => json(202, { challenge_id: CHALLENGE,
      expires_in_seconds: 300 } satisfies Schemas['CodeSent']),
    'POST /api/v1/patient-links/verify': () => json(200, { access_token: PSESSION,
      expires_at: new Date(Date.now() + 30 * 60_000).toISOString() } satisfies Schemas['PatientSessionOut']),
    'GET /api/v1/patient/order': () => json(200, patientOrder()),
    ...over,
  });
}

async function signInByCode(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
  await user.type(await screen.findByLabelText(/6-digit code/), '123456');
  await user.click(screen.getByRole('button', { name: 'Open my order' }));
}

describe('the patient door', () => {
  test('reads_the_token_from_the_fragment_and_removes_it_from_the_address_bar', async () => {
    door();
    arriveWithLink();
    renderAt('/o');
    await screen.findByText(new RegExp(MASK));
    expect(window.location.hash).toBe('');
    expect(window.location.href).not.toContain('onp_');
    expect(JSON.parse(sessionStorage.getItem('onp.link') ?? '{}').token).toBe(LINK);
  });

  test('token_travels_only_in_the_body', async () => {
    const user = userEvent.setup();
    const server = door();
    arriveWithLink();
    renderAt('/o');
    await signInByCode(user);
    await screen.findByText('Complete blood count');
    for (const route of ['POST /api/v1/patient-links/peek', 'POST /api/v1/patient-links/otp', 'POST /api/v1/patient-links/verify']) {
      const [c] = server.called(route);
      expect(c?.url).not.toContain('onp_');
      expect((c?.body as { token: string }).token).toBe(LINK);
      expect(c?.headers.get('X-Patient-Token')).toBeNull();
      expect(c?.headers.get('Authorization')).toBeNull();
    }
    expect(server.called('POST /api/v1/patient-links/verify')[0]?.body).toEqual({ token: LINK, challenge_id: CHALLENGE, code: '123456' });
    const [read] = server.called('GET /api/v1/patient/order');
    expect(read?.headers.get('X-Patient-Token')).toBe(PSESSION);
    expect(read?.url).toBe('/api/v1/patient/order');
  });

  test('reload_after_switching_to_sms_app_keeps_flow', async () => {
    const user = userEvent.setup();
    const server = door();
    arriveWithLink();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
    await screen.findByLabelText(/6-digit code/);
    cleanup();   // the phone discards the tab while the patient reads the SMS; the page loads again
    renderAt('/o');
    await user.type(await screen.findByLabelText(/6-digit code/), '123456');
    await user.click(screen.getByRole('button', { name: 'Open my order' }));
    await screen.findByText('Complete blood count');
    expect(server.called('POST /api/v1/patient-links/otp')).toHaveLength(1);   // no second code was asked for
    expect(server.called('POST /api/v1/patient-links/verify')[0]?.body).toMatchObject({ challenge_id: CHALLENGE });
    // ... and a reload with a live session goes straight back to the order.
    cleanup();
    renderAt('/o');
    await screen.findByText('Complete blood count');
    expect(server.called('POST /api/v1/patient-links/verify')).toHaveLength(1);
  });

  test('restored_patient_tab_after_its_expiry_starts_again_at_the_code', async () => {
    const server = door();
    storePatientSession({ expiresAt: new Date(Date.now() - 1000).toISOString() });
    renderAt('/o');
    expect(await screen.findByRole('button', { name: 'Send me the code' })).toBeInTheDocument();
    expect(server.called('GET /api/v1/patient/order')).toHaveLength(0);
    expect(sessionStorage.getItem('onp.session')).toBeNull();
  });

  test('restored_from_history_forgets_the_session_and_the_link', async () => {
    door();
    storePatientSession();
    vi.spyOn(performance, 'getEntriesByType').mockReturnValue([{ type: 'back_forward' } as unknown as PerformanceEntry]);
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'Open the link from your text message' })).toBeInTheDocument();
    expect(sessionStorage.getItem('onp.session')).toBeNull();
    expect(sessionStorage.getItem('onp.link')).toBeNull();
    vi.restoreAllMocks();
  });

  test('a_new_link_replaces_the_old_session', async () => {
    const server = door();
    storePatientSession();
    arriveWithLink(LINK2);
    renderAt('/o');
    await screen.findByRole('button', { name: 'Send me the code' });
    expect(sessionStorage.getItem('onp.session')).toBeNull();
    expect((server.called('POST /api/v1/patient-links/peek')[0]?.body as { token: string }).token).toBe(LINK2);
  });

  test('peek_shows_only_the_phone_mask', async () => {
    const server = door();
    arriveWithLink();
    renderAt('/o');
    expect(await screen.findByText(/we send a 6-digit code to 98xxxxxx01/)).toBeInTheDocument();
    expect(screen.queryByText('Complete blood count')).toBeNull();
    expect(screen.queryByText(/Sunrise Clinic/)).toBeNull();
    expect(server.called('GET /api/v1/patient/order')).toHaveLength(0);
    expect(server.called('POST /api/v1/patient-links/otp')).toHaveLength(0);   // a code only on the person's press
  });

  test('code_input_is_one_time_code_numeric', async () => {
    const user = userEvent.setup();
    door();
    arriveWithLink();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
    const input = await screen.findByLabelText(/6-digit code/);
    expect(input).toHaveAttribute('autocomplete', 'one-time-code');
    expect(input).toHaveAttribute('inputmode', 'numeric');
    // No maxlength: it would cut a pasted "123 456" to "123 45" before the digits are kept (web review r1, UX-19).
    await user.type(input, '12a4');
    await user.click(screen.getByRole('button', { name: 'Open my order' }));
    expect(await screen.findByText('Enter the 6 digits of the code.')).toBeInTheDocument();
  });

  test('resend_code_button_counts_down', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const server = door();
    arriveWithLink();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
    const resend = await screen.findByRole('button', { name: 'Send a new code' });
    expect(resend).toBeDisabled();
    expect(screen.getByText(/new code in (60|59) seconds/)).toBeInTheDocument();
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(screen.getByText(/new code in (30|29) seconds/)).toBeInTheDocument();
    expect(resend).toBeDisabled();
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    expect(resend).toBeEnabled();
    await user.click(resend);
    await waitFor(() => expect(server.called('POST /api/v1/patient-links/otp')).toHaveLength(2));
    expect(screen.getByRole('button', { name: 'Send a new code' })).toBeDisabled();
  });

  test('wrong_code_and_rate_limit_messages', async () => {
    const user = userEvent.setup();
    const server = door({ 'POST /api/v1/patient-links/verify': () => refusal(401, 'OTP_INVALID',
      'The code is wrong, expired or already used', 'code') });
    arriveWithLink();
    renderAt('/o');
    await signInByCode(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('The code is wrong, expired or already used');
    server.on('POST /api/v1/patient-links/otp', () => refusal(429, 'TOO_MANY_OTP_REQUESTS', 'Too many codes requested.'));
    sessionStorage.setItem('onp.link', JSON.stringify({ token: LINK, lastActivityAt: Date.now() }));
    cleanup();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Too many codes were asked for this phone');
  });

  test('uniform_not_found_page', async () => {
    door({ 'POST /api/v1/patient-links/peek': () => refusal(404, 'LINK_NOT_FOUND', 'This link is not valid.') });
    arriveWithLink();
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'This link cannot be opened' })).toBeInTheDocument();
    expect(screen.queryByLabelText(/6-digit code/)).toBeNull();
    expect(sessionStorage.getItem('onp.link')).toBeNull();
  });

  test('no_link_page', async () => {
    const server = door();
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'Open the link from your text message' })).toBeInTheDocument();
    expect(server.calls).toHaveLength(0);
  });

  test('cancelled_order_page', async () => {
    door({ 'POST /api/v1/patient-links/peek': () => refusal(410, 'ORDER_CANCELLED', 'This lab order was cancelled.') });
    arriveWithLink();
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'This order was cancelled' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Send me the code' })).toBeNull();
  });

  test('session_401_rechecks_the_link_and_shows_cancelled_on_410', async () => {
    const server = door({
      'GET /api/v1/patient/order': () => refusal(401, 'PATIENT_SESSION_INVALID', 'Open your link again'),
      'POST /api/v1/patient-links/peek': () => refusal(410, 'ORDER_CANCELLED', 'This lab order was cancelled.'),
    });
    storePatientSession();
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'This order was cancelled' })).toBeInTheDocument();
    expect(server.called('POST /api/v1/patient-links/peek')).toHaveLength(1);
    expect(screen.queryByRole('button', { name: 'Send me the code' })).toBeNull();
    expect(sessionStorage.getItem('onp.session')).toBeNull();
  });

  test('session_401_with_a_live_link_goes_to_the_code_step', async () => {
    door({ 'GET /api/v1/patient/order': () => refusal(401, 'PATIENT_SESSION_INVALID', 'Open your link again') });
    storePatientSession();
    renderAt('/o');
    expect(await screen.findByRole('button', { name: 'Send me the code' })).toBeInTheDocument();
  });

  test('session_ending_warning_2_minutes_before', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    door();
    storePatientSession({ expiresAt: new Date(Date.now() + 5 * 60_000).toISOString() });
    renderAt('/o');
    await screen.findByText('Complete blood count');
    expect(screen.queryByText('This page will close soon')).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(3 * 60_000 + 500); });
    expect(screen.getByRole('alert')).toHaveTextContent('This page will close soon');
    expect(screen.getByRole('alert')).toHaveTextContent(/closes at \d\d:\d\d IST/);
    await act(async () => { await vi.advanceTimersByTimeAsync(2 * 60_000); });
    expect(screen.getByRole('heading', { name: 'Your visit has ended' })).toBeInTheDocument();
    expect(screen.queryByText('Complete blood count')).toBeNull();
    expect(sessionStorage.getItem('onp.session')).toBeNull();
  });

  test('only_tokens_in_storage', async () => {
    const user = userEvent.setup();
    door();
    arriveWithLink();
    renderAt('/o');
    await signInByCode(user);
    await screen.findByText('Complete blood count');
    expect(localStorage.length).toBe(0);
    expect(document.cookie).toBe('');
    const keys = Object.keys(sessionStorage).sort();
    expect(keys).toEqual(['onp.link', 'onp.session']);
    const stored = JSON.stringify([sessionStorage.getItem('onp.link'), sessionStorage.getItem('onp.session')]);
    for (const secret of [MASK, '123456', 'Complete blood count', 'Asha', 'Sunrise']) expect(stored).not.toContain(secret);
  });

  test('door_is_axe_clean', async () => {
    const user = userEvent.setup();
    door();
    arriveWithLink();
    const { container } = renderAt('/o');
    await screen.findByRole('button', { name: 'Send me the code' });
    await expectNoAxeViolations(container);
    await user.click(screen.getByRole('button', { name: 'Send me the code' }));
    await screen.findByLabelText(/6-digit code/);
    await expectNoAxeViolations(container);
  });
});
