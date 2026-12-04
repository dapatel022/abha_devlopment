import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import type { LabAbhaReadiness } from '../../api/lab-types';
import { expectNoAxeViolations } from '../../test/axe';
import { labProfile, labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

describe('lab profile', () => {
  test('accepting_switch_shows_eligibility_reasons', async () => {
    const user = userEvent.setup();
    let accepting = false;
    const server = labServer({
      'GET /api/v1/members/me': () => json(200, labProfile({ accepting_orders: accepting })),
      'GET /api/v1/members/me/eligibility': () => json(200, { can_receive_orders: false, can_send_orders: null,
        reasons: accepting ? ['NO_PRICED_TESTS'] : ['NOT_ACCEPTING_ORDERS', 'NO_PRICED_TESTS', 'SOMETHING_NEW'] } satisfies Schemas['EligibilityOut']),
      'PUT /api/v1/members/me/accepting-orders': () => { accepting = true; return json(200, labProfile({ accepting_orders: true })); },
    });
    renderAt('/lab/profile');
    const box = await screen.findByRole('checkbox', { name: 'Accept new orders' });
    expect(box).not.toBeChecked();
    const why = screen.getByTestId('eligibility');
    expect(await within(why).findByText(/does NOT show your lab/)).toBeInTheDocument();
    expect(within(why).getByText(/the lab is not accepting orders/)).toBeInTheDocument();
    expect(within(why).getByText(/no test has a price yet/)).toBeInTheDocument();
    expect(within(why).getByText(/another reason \(SOMETHING_NEW\)/)).toBeInTheDocument();
    await user.click(box);
    await waitFor(() => expect(server.called('PUT /api/v1/members/me/accepting-orders')).toHaveLength(1));
    expect(server.called('PUT /api/v1/members/me/accepting-orders')[0]!.body).toEqual({ accepting: true });
    await waitFor(() => expect(box).toBeChecked());
    // the reasons are read again after the change (kills: a stale reason list)
    await waitFor(() => expect(within(screen.getByTestId('eligibility')).queryByText(/not accepting orders/)).toBeNull());
    expect(server.called('GET /api/v1/members/me/eligibility').length).toBeGreaterThanOrEqual(3);
  });

  test('hours_are_saved_split_and_shown_joined', async () => {
    const user = userEvent.setup();
    const server = labServer({
      'GET /api/v1/members/me': () => json(200, labProfile({ opening_hours: [{ day: 'MON', opens: '07:00', closes: '20:00' },
        { day: 'FRI', opens: '22:00', closes: '23:59' }, { day: 'SAT', opens: '00:00', closes: '06:00' }] })),
      'PATCH /api/v1/members/me': () => json(200, labProfile()),
    });
    renderAt('/lab/profile');
    expect(await screen.findByText('Fri 22:00 – Sat 06:00 (overnight)')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Add opening times' }));
    await user.selectOptions(screen.getByLabelText('Day (row 3)'), 'SAT');
    await user.type(screen.getByLabelText('Opens (row 3)'), '22:00');
    await user.type(screen.getByLabelText('Closes (row 3)'), '06:00');
    await user.click(screen.getByRole('button', { name: 'Save the changes' }));
    await waitFor(() => expect(server.called('PATCH /api/v1/members/me')).toHaveLength(1));
    // only the hours were sent (no identity dialog), as slots with opens < closes
    expect(server.called('PATCH /api/v1/members/me')[0]!.body).toEqual({ opening_hours: [
      { day: 'MON', opens: '07:00', closes: '20:00' }, { day: 'FRI', opens: '22:00', closes: '23:59' },
      { day: 'SAT', opens: '00:00', closes: '06:00' }, { day: 'SAT', opens: '22:00', closes: '23:59' },
      { day: 'SUN', opens: '00:00', closes: '06:00' }] });
  });

  test('saved_stays_on_screen_while_the_profile_is_read_again', async () => {
    // Plan WEB D1 (found by the first live run of e2e/lab-profile.spec.ts): the save re-reads the profile; while that
    // read took real network time the page showed "Loading…" instead of its sections, and "Saved." was lost with them.
    // The re-read here takes 50 ms (an instant answer hid it: React never drew "Loading…").
    const user = userEvent.setup();
    let saved = false;
    const server = labServer({
      'GET /api/v1/members/me': () => (saved ? new Promise<Response>((ok) => {
        setTimeout(() => ok(json(200, labProfile({ opening_hours: [{ day: 'MON', opens: '07:00', closes: '20:00' },
          { day: 'TUE', opens: '07:00', closes: '20:00' }] }))), 50); }) : json(200, labProfile())),
      'PATCH /api/v1/members/me': () => { saved = true; return json(200, labProfile()); },
    });
    renderAt('/lab/profile');
    await user.click(await screen.findByRole('button', { name: 'Add opening times' }));
    await user.selectOptions(screen.getByLabelText('Day (row 2)'), 'TUE');
    await user.type(screen.getByLabelText('Opens (row 2)'), '07:00');
    await user.type(screen.getByLabelText('Closes (row 2)'), '20:00');
    await user.click(screen.getByRole('button', { name: 'Save the changes' }));
    await waitFor(() => expect(server.called('PATCH /api/v1/members/me')).toHaveLength(1));
    await waitFor(() => expect(server.called('GET /api/v1/members/me').length).toBeGreaterThanOrEqual(2));
    await new Promise((r) => { setTimeout(r, 120); });
    expect(screen.getByText('Saved.')).toBeInTheDocument();
    expect(screen.queryByText('Loading…')).toBeNull();
  });

  test('identity_change_warns_new_orders_pause', async () => {
    const user = userEvent.setup();
    const server = labServer({ 'PATCH /api/v1/members/me': () => json(200, labProfile({ legal_name: 'City Lab Two',
      reverification_required: true, reverification_fields: ['legal_name'] })) });
    renderAt('/lab/profile');
    const name = await screen.findByLabelText(/Legal name of the lab/);
    await user.clear(name);
    await user.type(name, 'City Lab Two');
    await user.click(screen.getByRole('button', { name: 'Save the changes' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/You changed the legal name/)).toBeInTheDocument();
    expect(within(dialog).getByText(/the lab list does not show your lab and no new order can choose it/)).toBeInTheDocument();
    expect(server.called('PATCH /api/v1/members/me')).toHaveLength(0);   // kills: saving before the warning
    await user.click(within(dialog).getByRole('button', { name: 'Save and wait for the check' }));
    await waitFor(() => expect(server.called('PATCH /api/v1/members/me')).toHaveLength(1));
    expect(server.called('PATCH /api/v1/members/me')[0]!.body).toEqual({ legal_name: 'City Lab Two' });
  });

  test('a_pending_lab_changes_identity_without_the_warning', async () => {
    const user = userEvent.setup();
    const server = labServer({ 'PATCH /api/v1/members/me': () => json(200, labProfile()) },
      { profile: { verification_status: 'PENDING', verified_at: null } });
    renderAt('/lab/profile');
    const city = await screen.findByLabelText(/City or town/);
    await user.clear(city);
    await user.type(city, 'Mysuru');
    await user.click(screen.getByRole('button', { name: 'Save the changes' }));
    await waitFor(() => expect(server.called('PATCH /api/v1/members/me')).toHaveLength(1));
    expect(server.called('PATCH /api/v1/members/me')[0]!.body).toEqual({ address: { line1: '5 Hill Road', line2: null,
      city: 'Mysuru', district: null, state: 'KA', pincode: '560034' } });
  });

  test('hfr_nabl_webhook_changes_show_pending', async () => {
    const user = userEvent.setup();
    const server = labServer({
      'GET /api/v1/members/me': () => json(200, labProfile({ hfr_id: 'IN2900000001', nabl_number: 'MC-1',
        webhook_url: 'https://lab.example/old', pending_webhook_url: 'https://lab.example/new',
        pending_changes: { hfr_id: 'IN2900000002', nabl_number: 'MC-2' } })),
      'PATCH /api/v1/members/me': () => json(200, labProfile()),
    });
    renderAt('/lab/profile');
    const held = await screen.findByTestId('held-changes');
    expect(within(held).getByText(/HFR \(facility registry\) id.*in use now IN2900000001; waiting: IN2900000002/)).toBeInTheDocument();
    expect(within(held).getByText(/NABL certificate number.*in use now MC-1; waiting: MC-2/)).toBeInTheDocument();
    expect(within(held).getByText(/Webhook address.*in use now https:\/\/lab.example\/old; waiting: https:\/\/lab.example\/new/))
      .toBeInTheDocument();
    // a held field's change asks nothing first (business is not paused) and sends only that field
    const hfr = screen.getByLabelText(/HFR \(facility registry\) id/);
    await user.clear(hfr);
    await user.type(hfr, 'IN2900000003');
    await user.click(screen.getByRole('button', { name: 'Save the changes' }));
    await waitFor(() => expect(server.called('PATCH /api/v1/members/me')).toHaveLength(1));
    expect(server.called('PATCH /api/v1/members/me')[0]!.body).toEqual({ hfr_id: 'IN2900000003' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  test('hfr_in_use_is_explained_in_our_words', async () => {
    const user = userEvent.setup();
    labServer({ 'PATCH /api/v1/members/me': () => refusal(409, 'HFR_ID_IN_USE', 'Another approved lab already holds this HFR id', 'hfr_id') });
    renderAt('/lab/profile');
    await user.type(await screen.findByLabelText(/HFR \(facility registry\) id/), 'IN2900000003');
    await user.click(screen.getByRole('button', { name: 'Save the changes' }));
    expect(await screen.findByText(/already has this HFR id on record for another lab/)).toBeInTheDocument();
  });

  test('accredited_only_after_the_network_checked_nabl', async () => {
    labServer({}, { profile: { nabl_number: 'MC-1', nabl_verified: false } });
    const first = renderAt('/lab/profile');
    expect(await screen.findByText(/NABL number MC-1 is on record but the network has not checked it yet/)).toBeInTheDocument();
    expect(screen.queryByText('NABL accredited — checked by the network')).toBeNull();   // kills: accredited from the number alone
    first.unmount();
    vi.unstubAllGlobals();
    labServer({}, { profile: { nabl_number: 'MC-1', nabl_verified: true } });
    renderAt('/lab/profile');
    expect(await screen.findByText('NABL accredited — checked by the network')).toBeInTheDocument();
  });

  test('location_shown_and_changed_only_from_a_pincode', async () => {
    labServer({});
    renderAt('/lab/profile');
    expect(await screen.findByText('Location on record: latitude 12.9352, longitude 77.6245.')).toBeInTheDocument();
    // C3: the change goes through a pincode look-up (c3.test.tsx), never typed coordinates (carry-forward l.105).
    expect(screen.getByRole('button', { name: 'Find this pincode\'s location' })).toBeInTheDocument();
    expect(screen.queryByLabelText(/latitude/i)).toBeNull();
  });

  test('profile_page_is_axe_clean', async () => {
    labServer({});
    renderAt('/lab/profile');
    await screen.findByLabelText(/Legal name of the lab/);
    await expectNoAxeViolations(document.body);
  });
});

describe('ABHA readiness', () => {
  const READY: LabAbhaReadiness = { abdm_enabled: true, ready: false, missing: ['NO_HFR_ID', 'NO_DPA'],
    explanations: ['SERVER SENTENCE ONE, exactly as sent.', 'Server sentence two (verbatim).'], hfr_id_released: false,
    hfr_id_held_for_review: false, hip_name: null, bridge_missing_since: null, linked_records_served: true };

  test('readiness_shows_the_servers_explanations_verbatim', async () => {
    labServer({ 'GET /api/v1/lab/abdm/readiness': () => json(200, READY satisfies LabAbhaReadiness) });
    renderAt('/lab/abha');
    expect(await screen.findByText(/Not ready: new reports are NOT added/)).toBeInTheDocument();
    expect(screen.getByText('SERVER SENTENCE ONE, exactly as sent.')).toBeInTheDocument();
    expect(screen.getByText('Server sentence two (verbatim).')).toBeInTheDocument();
    expect(screen.getByText(/Records already added from your lab are still available/)).toBeInTheDocument();
    expect(screen.queryByText('NO_DPA')).toBeNull();   // codes are never shown in place of the server's words
    await expectNoAxeViolations(document.body);
  });

  test('abdm_off_is_said_first', async () => {
    labServer({ 'GET /api/v1/lab/abdm/readiness': () => json(200, { ...READY, abdm_enabled: false, ready: true,
      missing: [], explanations: [], hip_name: 'CITYLAB' } satisfies LabAbhaReadiness) });
    renderAt('/lab/abha');
    expect(await screen.findByText(/switched off for the whole network/)).toBeInTheDocument();
    expect(screen.getByText('Name patients see in their ABHA app: CITYLAB')).toBeInTheDocument();
  });
});
