/** Plan WEB C3: a lab's location from its pincode (B5) — the lab's joining form and its profile. Never typed
 *  coordinates; an approximate or unknown pincode is refused with the server's own sentence. */
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { LADMIN_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler, type Seen } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });
// The public and lab chunks are loaded once before the first test (their lazy imports are slow on a loaded host).
beforeAll(async () => {
  await import('../../areas/public/PublicArea');
  await import('../../areas/lab/LabArea');
}, 120_000);

const TOKEN = 'oni_LabJoinToken_abcdefghijklmnopqrstuv';
const PEEK = 'POST /api/v1/public/invites/peek';
const COMPLETE = 'POST /api/v1/public/invites/complete';
const POINT = 'GET /api/v1/public/pincodes/560034';
const APPROXIMATE = 'This pincode\'s location is only approximate; use the pincode of the lab\'s street or ask the network';
const UNKNOWN = 'This pincode has no location on the network yet';

function labPeek(): Schemas['InvitePeek'] {
  return { purpose: 'MEMBER_JOIN', member_kind: 'LAB', legal_name: 'Hill Diagnostics', destination_mask: '******0101',
    expires_at: '2026-12-05T08:35:00Z', role: null };
}

function joinServer(extra: Record<string, Handler> = {}) {
  return fakeServer({
    [PEEK]: () => json(200, labPeek()),
    [POINT]: () => json(200, { pincode: '560034', latitude: 12.9352, longitude: 77.6245 } satisfies Schemas['PincodePoint']),
    [COMPLETE]: () => json(200, { purpose: 'MEMBER_JOIN', member_id: 'aaaaaaaa-0000-4000-8000-0000000000c3',
      channel_confirmed: true, next_step: 'SIGN_IN' } satisfies Schemas['InviteCompleted']),
    'GET /api/v1/public/pincodes/110099': () => refusal(422, 'PINCODE_APPROXIMATE', APPROXIMATE, 'pincode'),
    'GET /api/v1/public/pincodes/999999': () => refusal(422, 'PINCODE_UNKNOWN', UNKNOWN, 'pincode'),
    ...extra,
  });
}

async function fillLab(user: ReturnType<typeof userEvent.setup>, opts: { hours?: boolean; ce?: boolean } = {}) {
  await user.type(await screen.findByLabelText(/Address line 1/), '5 Hill Road');
  await user.type(screen.getByLabelText(/^City/), 'Bengaluru');
  await user.selectOptions(screen.getByLabelText(/^State \*/), 'KA');
  await user.type(screen.getByLabelText(/^Pincode \*/), '560034');
  if (opts.ce !== false) {
    await user.type(screen.getByLabelText(/^Registration number/), 'KA/CE/1234');
    await user.selectOptions(screen.getByLabelText(/State that registered the lab/), 'KA');
  }
  if (opts.hours !== false) {
    await user.type(screen.getByLabelText(/Opens \(row 1\)/), '07:00');
    await user.type(screen.getByLabelText(/Closes \(row 1\)/), '20:00');
  }
  await user.type(screen.getByLabelText(/Your full name/), 'Ravi Kumar');
  await user.type(screen.getByLabelText(/Your mobile number/), '9876500101');
}

const sentData = (c: Seen | undefined) => (c?.body as { data?: Record<string, unknown> } | undefined)?.data;

describe('the lab joining form (C3)', () => {
  test('location_comes_from_the_pincode', async () => {
    const user = userEvent.setup();
    const s = joinServer();
    renderAt(`/join#${TOKEN}`);
    await fillLab(user);
    // The location box takes the address's pincode; one press asks the server for its point.
    expect(screen.getByLabelText(/Pincode for the lab's location/)).toHaveValue('560034');
    await user.click(screen.getByRole('button', { name: 'Find this pincode\'s location' }));
    expect(await screen.findByTestId('lab-location')).toHaveTextContent('centre of pincode 560034');
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    await screen.findByRole('link', { name: 'Sign in' });
    const data = sentData(s.called(COMPLETE)[0]);
    expect(data).toMatchObject({ kind: 'LAB', legal_name: 'Hill Diagnostics', location: { latitude: 12.9352, longitude: 77.6245 },
      ce_registration: { number: 'KA/CE/1234', state: 'KA' }, opening_hours: [{ day: 'MON', opens: '07:00', closes: '20:00' }],
      admin: { full_name: 'Ravi Kumar', phone: '9876500101' } });
    expect(s.called(POINT)[0]!.headers.get('Authorization')).toBeNull();
  });

  test('no_send_before_the_location_is_found', async () => {
    const user = userEvent.setup();
    const s = joinServer();
    renderAt(`/join#${TOKEN}`);
    await fillLab(user);
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(await screen.findByText('Find the location of the lab\'s pincode before sending.')).toBeInTheDocument();
    expect(s.called(COMPLETE)).toHaveLength(0);
  });

  test('approximate_pincode_refused_with_the_servers_message', async () => {
    const user = userEvent.setup();
    const s = joinServer();
    renderAt(`/join#${TOKEN}`);
    await fillLab(user);
    const box = screen.getByLabelText(/Pincode for the lab's location/);
    await user.clear(box);
    await user.type(box, '110099');
    await user.click(screen.getByRole('button', { name: 'Find this pincode\'s location' }));
    expect(await screen.findByText(APPROXIMATE)).toBeInTheDocument();
    expect(screen.queryByTestId('lab-location')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(s.called(COMPLETE)).toHaveLength(0);
  });

  test('unknown_pincode_message', async () => {
    const user = userEvent.setup();
    joinServer();
    renderAt(`/join#${TOKEN}`);
    await fillLab(user);
    const box = screen.getByLabelText(/Pincode for the lab's location/);
    await user.clear(box);
    await user.type(box, '999999');
    await user.click(screen.getByRole('button', { name: 'Find this pincode\'s location' }));
    expect(await screen.findByText(UNKNOWN)).toBeInTheDocument();
  });

  test('a_changed_pincode_needs_a_new_look_up', async () => {
    const user = userEvent.setup();
    const s = joinServer();
    renderAt(`/join#${TOKEN}`);
    await fillLab(user);
    await user.click(screen.getByRole('button', { name: 'Find this pincode\'s location' }));
    await screen.findByTestId('lab-location');
    await user.type(screen.getByLabelText(/Pincode for the lab's location/), '{Backspace}5');
    expect(screen.queryByTestId('lab-location')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(s.called(COMPLETE)).toHaveLength(0);
  });

  test('no_coordinate_inputs_anywhere', async () => {
    joinServer();
    const { container } = renderAt(`/join#${TOKEN}`);
    await screen.findByLabelText(/Pincode for the lab's location/);
    expect(screen.queryByLabelText(/latitude|longitude|coordinate/i)).toBeNull();
    expect(container.querySelectorAll('input[type="number"], input[name*="lat" i], input[name*="lon" i]')).toHaveLength(0);
  });

  test('ce_registration_and_opening_hours_required', async () => {
    const user = userEvent.setup();
    const s = joinServer();
    renderAt(`/join#${TOKEN}`);
    await fillLab(user, { hours: false, ce: false });
    await user.click(screen.getByRole('button', { name: 'Find this pincode\'s location' }));
    await screen.findByTestId('lab-location');
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    expect(await screen.findByText(/Enter the registration number/)).toBeInTheDocument();
    expect(screen.getByText(/Choose the state that registered the lab/)).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Opening hours' })).toHaveTextContent(/time|hour/i);
    expect(s.called(COMPLETE)).toHaveLength(0);
  });

  test('an_overnight_row_is_sent_as_two_slots', async () => {
    const user = userEvent.setup();
    const s = joinServer();
    renderAt(`/join#${TOKEN}`);
    await fillLab(user, { hours: false });
    await user.selectOptions(screen.getByLabelText(/Day \(row 1\)/), 'SAT');
    await user.type(screen.getByLabelText(/Opens \(row 1\)/), '22:00');
    await user.type(screen.getByLabelText(/Closes \(row 1\)/), '06:00');
    await user.click(screen.getByRole('button', { name: 'Find this pincode\'s location' }));
    await screen.findByTestId('lab-location');
    await user.click(screen.getByRole('button', { name: 'Send to the network' }));
    await screen.findByRole('link', { name: 'Sign in' });
    expect(sentData(s.called(COMPLETE)[0])?.opening_hours).toEqual([{ day: 'SAT', opens: '22:00', closes: '23:59' },
      { day: 'SUN', opens: '00:00', closes: '06:00' }]);
  });

  test('lab_join_form_is_axe_clean', async () => {
    const user = userEvent.setup();
    joinServer();
    const { container } = renderAt(`/join#${TOKEN}`);
    await fillLab(user);
    await user.click(screen.getByRole('button', { name: 'Find this pincode\'s location' }));
    await screen.findByTestId('lab-location');
    await expectNoAxeViolations(container);
  });
});

describe('the lab profile location (C3)', () => {
  function profile(over: Partial<Schemas['MemberProfileOut']> = {}) {
    return { id: LADMIN_M.member_id, kind: 'LAB', legal_name: 'City Lab', verification_status: 'APPROVED', suspended: false,
      suspension_reason: null, reverification_required: false, reverification_fields: [], accepting_orders: true,
      address: { line1: '5 Road', line2: null, city: 'Bengaluru', district: null, state: 'KA', pincode: '560034' },
      ce_registration: { number: 'KA/CE/1', state: 'KA' }, location: { latitude: 12.9, longitude: 77.6 },
      opening_hours: [{ day: 'MON', opens: '07:00', closes: '20:00' }], hfr_id: null, nabl_number: null,
      nabl_verified: false, webhook_url: null, pending_webhook_url: null, pending_changes: null, ...over } as unknown as
      Schemas['MemberProfileOut'];
  }

  function openProfile(p = profile(), extra: Record<string, Handler> = {}) {
    storeSession({ membershipId: LADMIN_M.id });
    return fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([LADMIN_M])),
      'GET /api/v1/members/me': () => json(200, p),
      'GET /api/v1/members/me/eligibility': () => json(200, { can_receive_orders: true, can_send_orders: null,
        reasons: [] } satisfies Schemas['EligibilityOut']),
      'GET /api/v1/public/pincodes/560095': () => json(200, { pincode: '560095', latitude: 12.95, longitude: 77.61 } satisfies
        Schemas['PincodePoint']),
      'PATCH /api/v1/members/me': () => json(200, p),
      ...extra,
    });
  }

  test('profile_location_change_warns_reverification', async () => {
    const user = userEvent.setup();
    const s = openProfile();
    renderAt('/lab/profile');
    const section = await screen.findByRole('region', { name: 'Location in the lab list' });
    expect(section).toHaveTextContent('latitude 12.9, longitude 77.6');
    const box = within(section).getByLabelText(/Pincode for the lab's location/);
    expect(box).toHaveValue('560034');
    await user.clear(box);
    await user.type(box, '560095');
    await user.click(within(section).getByRole('button', { name: 'Find this pincode\'s location' }));
    await within(section).findByTestId('lab-location');
    await user.click(within(section).getByRole('button', { name: 'Use this location' }));
    const dialog = await screen.findByRole('dialog', { name: 'Change the lab\'s location?' });
    expect(dialog).toHaveTextContent(/checks the lab again/);
    expect(s.called('PATCH /api/v1/members/me')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, change the location' }));
    expect(await screen.findByText('The location was saved.')).toBeInTheDocument();
    expect(s.called('PATCH /api/v1/members/me')[0]!.body).toEqual({ location: { latitude: 12.95, longitude: 77.61 } });
  });

  test('a_pending_lab_changes_its_location_without_the_warning', async () => {
    const user = userEvent.setup();
    const s = openProfile(profile({ verification_status: 'PENDING' }));
    renderAt('/lab/profile');
    const section = await screen.findByRole('region', { name: 'Location in the lab list' });
    const box = within(section).getByLabelText(/Pincode for the lab's location/);
    await user.clear(box);
    await user.type(box, '560095');
    await user.click(within(section).getByRole('button', { name: 'Find this pincode\'s location' }));
    await within(section).findByTestId('lab-location');
    await user.click(within(section).getByRole('button', { name: 'Use this location' }));
    expect(await screen.findByText('The location was saved.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(s.called('PATCH /api/v1/members/me')).toHaveLength(1);
  });

  test('profile_has_no_coordinate_inputs', async () => {
    openProfile();
    const { container } = renderAt('/lab/profile');
    await screen.findByRole('region', { name: 'Location in the lab list' });
    expect(screen.queryByLabelText(/latitude|longitude|coordinate/i)).toBeNull();
    expect(container.querySelectorAll('input[type="number"]')).toHaveLength(0);
    await expectNoAxeViolations(container);
  });
});
