import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Seen } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const TOKEN = 'oni_JoinTestToken_abcdefghijklmnop123';
// B10: the token travels only in POST bodies (backend/app/joining/router.py).
const PEEK = 'POST /api/v1/public/invites/peek';
const SUBMIT = 'POST /api/v1/public/invites/complete';
/** The form the page sent inside `{token, data}`. */
const sent = (c: Seen | undefined) => (c?.body as { data?: unknown } | undefined)?.data;

function peek(over: Partial<Schemas['InvitePeek']> = {}): Schemas['InvitePeek'] {
  return { purpose: 'MEMBER_JOIN', member_kind: 'CLINIC', legal_name: 'Sunrise Clinic', destination_mask: '******0101',
    expires_at: '2026-12-05T08:35:00Z', role: null, ...over };
}

function done(next_step: Schemas['InviteCompleted']['next_step'], purpose = 'MEMBER_JOIN'): Schemas['InviteCompleted'] {
  return { purpose, member_id: 'aaaaaaaa-0000-4000-8000-000000000001', channel_confirmed: true, next_step };
}

async function fillClinic(user: ReturnType<typeof userEvent.setup>, opts: { council?: boolean } = {}) {
  await user.type(await screen.findByLabelText(/Address line 1/), '9 Test Lane');
  await user.type(screen.getByLabelText(/^City/), 'Bengaluru');
  await user.selectOptions(screen.getByLabelText(/^State/), 'KA');
  await user.type(screen.getByLabelText(/^Pincode/), '560034');
  await user.type(screen.getByLabelText(/Doctor 1: full name/), 'Dr. Asha Rao');
  if (opts.council !== false) {
    await user.selectOptions(screen.getByLabelText(/Doctor 1: medical council/), 'SMC-KA');
    await user.type(screen.getByLabelText(/Doctor 1: registration number/), 'KA/12345');
  }
  await user.type(screen.getByLabelText(/Your full name/), 'Dr. Asha Rao');
  await user.type(screen.getByLabelText(/Your mobile number/), '9876500101');
}

describe('join by invite', () => {
  test('token_leaves_the_address_bar', async () => {
    fakeServer({ [PEEK]: () => json(200, peek()) });
    const { router } = renderAt(`/join/${TOKEN}`);
    await screen.findByRole('heading', { name: /Join the network/ });
    await waitFor(() => expect(router.state.location.pathname).toBe('/join'));
    expect(router.state.location.pathname).not.toContain('oni_');
    // Stored with the time of its last use (the restore rule — web review r1, SEC-4).
    expect(JSON.parse(sessionStorage.getItem('oni.invite') ?? '{}').token).toBe(TOKEN);
  });

  test('a_reload_on_the_scrubbed_address_keeps_the_invite', async () => {
    sessionStorage.setItem('oni.invite', JSON.stringify({ token: TOKEN, lastActivityAt: Date.now() }));
    fakeServer({ [PEEK]: () => json(200, peek()) });
    renderAt('/join');
    expect(await screen.findByText(/Sunrise Clinic/)).toBeInTheDocument();
  });

  test('opening_the_link_only_peeks', async () => {
    const server = fakeServer({ [PEEK]: () => json(200, peek()) });
    renderAt(`/join/${TOKEN}`);
    await screen.findByLabelText(/Address line 1/);
    expect(server.calls.map((c) => `${c.method} ${c.path}`)).toEqual([PEEK]);
  });

  test('clinic_form_needs_one_doctor_with_council_and_registration', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ [PEEK]: () => json(200, peek()), [SUBMIT]: () => json(200, done('SIGN_IN')) });
    renderAt(`/join/${TOKEN}`);
    await fillClinic(user, { council: false });
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(await screen.findByText(/Choose the doctor's medical council/)).toBeInTheDocument();
    expect(screen.getByText(/Enter the doctor's registration number/)).toBeInTheDocument();
    expect(server.called(SUBMIT)).toHaveLength(0);
  });

  test('clinic_form_sends_the_profile_and_the_admin', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ [PEEK]: () => json(200, peek()), [SUBMIT]: () => json(200, done('SIGN_IN')) });
    renderAt(`/join/${TOKEN}`);
    await fillClinic(user);
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    await screen.findByRole('heading', { name: /You have joined/ });
    expect(sent(server.called(SUBMIT)[0])).toEqual({ kind: 'CLINIC', legal_name: 'Sunrise Clinic',
      address: { line1: '9 Test Lane', city: 'Bengaluru', state: 'KA', pincode: '560034' },
      doctors: [{ full_name: 'Dr. Asha Rao', council: 'SMC-KA', registration_number: 'KA/12345' }],
      admin: { full_name: 'Dr. Asha Rao', phone: '9876500101' } });
  });

  test('admin_can_say_i_am_doctor_n', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ [PEEK]: () => json(200, peek()), [SUBMIT]: () => json(200, done('SIGN_IN')) });
    renderAt(`/join/${TOKEN}`);
    await fillClinic(user);
    await user.click(screen.getByRole('button', { name: 'Add another doctor' }));
    await user.type(screen.getByLabelText(/Doctor 2: full name/), 'Dr. Vikram Iyer');
    await user.selectOptions(screen.getByLabelText(/Doctor 2: medical council/), 'NMC');
    await user.type(screen.getByLabelText(/Doctor 2: registration number/), 'NMC/777');
    await user.selectOptions(screen.getByLabelText(/Are you one of these doctors/), '1');
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    await screen.findByRole('heading', { name: /You have joined/ });
    const body = sent(server.called(SUBMIT)[0]) as { admin: { doctor_index?: number }; doctors: unknown[] };
    expect(body.doctors).toHaveLength(2);
    expect(body.admin.doctor_index).toBe(1);
  });

  test('app_form_needs_an_https_webhook', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ [PEEK]: () => json(200, peek({ member_kind: 'APP', legal_name: 'Care EHR' })),
      [SUBMIT]: () => json(200, done('AWAIT_VERIFICATION')) });
    renderAt(`/join/${TOKEN}`);
    await user.selectOptions(await screen.findByLabelText(/Kind of software/), 'EHR');
    await user.type(screen.getByLabelText(/Webhook address/), 'http://care.example/hooks');
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(await screen.findByText(/must start with https:\/\//)).toBeInTheDocument();
    expect(server.called(SUBMIT)).toHaveLength(0);
    await user.clear(screen.getByLabelText(/Webhook address/));
    await user.type(screen.getByLabelText(/Webhook address/), 'https://care.example/hooks');
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    await screen.findByText(/The network checks your details next/);
    expect(sent(server.called(SUBMIT)[0])).toEqual({ kind: 'APP', legal_name: 'Care EHR', app_kind: 'EHR',
      webhook_url: 'https://care.example/hooks' });
  });

  test('used_or_expired_link_says_so_plainly', async () => {
    fakeServer({ [PEEK]: () => refusal(404, 'INVITE_NOT_FOUND', 'This link is not valid.') });
    renderAt(`/join/${TOKEN}`);
    expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
    expect(screen.getByText(/already been used or has expired/)).toBeInTheDocument();
    expect(sessionStorage.getItem('oni.invite')).toBeNull();
  });

  test('a_link_used_up_while_the_form_was_open_says_so', async () => {
    const user = userEvent.setup();
    fakeServer({ [PEEK]: () => json(200, peek()), [SUBMIT]: () => refusal(404, 'INVITE_NOT_FOUND', 'Not valid') });
    renderAt(`/join/${TOKEN}`);
    await fillClinic(user);
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
  });

  test('a_field_refusal_is_shown_as_the_api_said', async () => {
    const user = userEvent.setup();
    fakeServer({ [PEEK]: () => json(200, peek()),
      [SUBMIT]: () => refusal(422, 'VALIDATION_ERROR', 'admin.phone: this number cannot be used', 'admin.phone') });
    renderAt(`/join/${TOKEN}`);
    await fillClinic(user);
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(await screen.findByText('admin.phone: this number cannot be used')).toBeInTheDocument();
  });

  test('next_step_sign_in_offers_sign_in', async () => {
    const user = userEvent.setup();
    fakeServer({ [PEEK]: () => json(200, peek()), [SUBMIT]: () => json(200, done('SIGN_IN')) });
    renderAt(`/join/${TOKEN}`);
    await fillClinic(user);
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(await screen.findByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/sign-in');
    expect(sessionStorage.getItem('oni.invite')).toBeNull();
  });

  test('await_verification_says_the_network_checks_next', async () => {
    const user = userEvent.setup();
    fakeServer({ [PEEK]: () => json(200, peek({ member_kind: 'APP' })),
      [SUBMIT]: () => json(200, done('AWAIT_VERIFICATION')) });
    renderAt(`/join/${TOKEN}`);
    await user.selectOptions(await screen.findByLabelText(/Kind of software/), 'PHR');
    await user.type(screen.getByLabelText(/Webhook address/), 'https://care.example/hooks');
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(await screen.findByText(/The network checks your details next/)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Sign in' })).toBeNull();
  });

  test('staff_invite_is_accepted_with_one_press', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ [PEEK]: () => json(200, peek({ purpose: 'STAFF_JOIN', role: 'CLINIC_STAFF' })),
      [SUBMIT]: () => json(200, done('SIGN_IN', 'STAFF_JOIN')) });
    renderAt(`/join/${TOKEN}`);
    expect(await screen.findByText(/as Clinic staff/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Accept and join' }));
    await screen.findByRole('link', { name: 'Sign in' });
    expect(sent(server.called(SUBMIT)[0])).toEqual({ accept: true });
  });

  test('contact_change_is_confirmed_with_one_press', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ [PEEK]: () => json(200, peek({ purpose: 'CONTACT_CHANGE' })),
      [SUBMIT]: () => json(200, done('NONE', 'CONTACT_CHANGE')) });
    renderAt(`/join/${TOKEN}`);
    await user.click(await screen.findByRole('button', { name: 'Confirm this contact' }));
    expect(await screen.findByText(/new contact is confirmed/)).toBeInTheDocument();
    expect(sent(server.called(SUBMIT)[0])).toEqual({ confirm: true });
  });

  test('lab_invites_open_the_lab_form', async () => {
    // C3: the lab's own form (its location from the pincode — c3.test.tsx).
    fakeServer({ [PEEK]: () => json(200, peek({ member_kind: 'LAB', legal_name: 'City Lab' })) });
    renderAt(`/join/${TOKEN}`);
    expect(await screen.findByLabelText(/Pincode for the lab's location/)).toBeInTheDocument();
    expect(screen.getByLabelText(/^Registration number/)).toBeInTheDocument();
  });

  test('token_goes_only_to_the_invite_route', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ [PEEK]: () => json(200, peek()), [SUBMIT]: () => json(200, done('SIGN_IN')) });
    renderAt(`/join/${TOKEN}`);
    await fillClinic(user);
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    await screen.findByRole('link', { name: 'Sign in' });
    const carrying = (c: Seen) => c.url.includes(TOKEN) || JSON.stringify(c.body ?? '').includes(TOKEN)
      || [...c.headers.values()].some((v) => v.includes(TOKEN));
    expect(server.calls.filter(carrying).map((c) => `${c.method} ${c.path}`))
      .toEqual([PEEK, SUBMIT]);
    expect(server.calls.every((c) => c.headers.get('Authorization') === null)).toBe(true);
    expect(server.calls.filter((c) => !c.path.startsWith('/api/v1/public/invites/'))).toEqual([]);
  });

  test('a_double_press_sends_once', async () => {
    const user = userEvent.setup();
    let release: () => void = () => undefined;
    const server = fakeServer({ [PEEK]: () => json(200, peek()),
      [SUBMIT]: () => new Promise<Response>((ok) => { release = () => ok(json(200, done('SIGN_IN'))); }) });
    renderAt(`/join/${TOKEN}`);
    await fillClinic(user);
    const send = screen.getByRole('button', { name: 'Send to the network' });
    await user.click(send);
    await user.click(send);
    release();
    await screen.findByRole('link', { name: 'Sign in' });
    expect(server.called(SUBMIT)).toHaveLength(1);
  });

  test('join_pages_are_axe_clean', async () => {
    fakeServer({ [PEEK]: () => json(200, peek()) });
    const { container } = renderAt(`/join/${TOKEN}`);
    await screen.findByLabelText(/Address line 1/);
    await expectNoAxeViolations(container);
  });
});
