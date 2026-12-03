/** Web review round 1 — clinic and settings pages (Y-1, Y-3, Y-4, UX-16/17/18/27/33/34, API-7..API-13). */
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { CADMIN_M, DOCTOR_M, STAFF_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler, type Seen } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });
type U = ReturnType<typeof userEvent.setup>;

const ORDER_ID = '0d000000-0000-4000-8000-0000000000aa';
const DOCTOR: Schemas['DoctorOut'] = { id: 'd0000000-0000-4000-8000-000000000001', full_name: 'Dr. Asha Rao', council: 'NMC',
  registration_number: 'N/1', hpr_id: null, has_login: true, is_active: true, verification_status: 'APPROVED',
  created_at: '2026-11-01T08:35:00Z' };
const CATALOGUE: Schemas['CatalogueTestOut'][] = [
  { id: 't1', code: 'CBC', name: 'Complete blood count', components: [], is_panel: false, loinc_code: null, retired: false,
    specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' },
  { id: 't2', code: 'HBA1C', name: 'HbA1c', components: [], is_panel: false, loinc_code: null, retired: false,
    specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' },
];
const CREATED: Schemas['OrderCreated'] = { id: ORDER_ID, short_ref: 'ABCD1234', status: 'AWAITING_PATIENT_CHOICE', choice_mode: 'ASK_PATIENT',
  chosen_by: null, lab_id: null, suggested_lab_id: null, order_kind: 'LAB', created_at: '2026-12-03T08:35:00Z' };

function orderServer(m = DOCTOR_M, create: Handler = () => json(201, CREATED), extra: Record<string, Handler> = {}) {
  storeSession({ membershipId: m.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([m])),
    'GET /api/v1/catalogue/tests': () => json(200, { items: CATALOGUE, total: 2 } satisfies Schemas['CataloguePage']),
    'GET /api/v1/members/me/doctors': () => json(200, { items: [DOCTOR] } satisfies Schemas['DoctorList']),
    'POST /api/v1/orders': create,
    ...extra,
  });
}

async function fill(user: U, phone = '9812340401', again = phone) {
  await user.type(await screen.findByLabelText(/Patient's full name/), 'Meera Iyer');
  await user.type(screen.getByLabelText(/Patient's mobile number/), phone);
  await user.type(screen.getByLabelText(/Type the mobile number again/), again);
  await user.click(screen.getByRole('radio', { name: 'Female' }));
  await user.type(screen.getByLabelText(/Age in years/), '38');
  await user.click(screen.getByRole('checkbox', { name: /Complete blood count/ }));
  await user.click(screen.getByRole('radio', { name: /Ask the patient to choose/ }));
}

describe('a new order is reviewed before it is sent (Y-1)', () => {
  test('enter_in_find_a_test_never_places_the_order', async () => {
    const user = userEvent.setup();
    const server = orderServer();
    renderAt('/orders/new');
    await fill(user);
    // kills: the browser's implicit submission placing the order from a text field.
    await user.type(screen.getByLabelText(/Find a test/), 'hba{Enter}');
    for (const label of [/Patient's full name/, /Patient's mobile number/, /Age in years/]) {
      await user.type(screen.getByLabelText(label), '{Enter}');
    }
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(server.called('POST /api/v1/orders')).toHaveLength(0);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  test('review_shows_the_mobile_back_in_groups_and_only_place_order_sends', async () => {
    const user = userEvent.setup();
    const server = orderServer();
    renderAt('/orders/new');
    await fill(user);
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    const dialog = await screen.findByRole('dialog', { name: /Check the order/ });
    expect(dialog).toHaveTextContent('+91 98123 40401');
    expect(dialog).toHaveTextContent('Meera Iyer');
    expect(dialog).toHaveTextContent('Complete blood count');
    expect(dialog).toHaveTextContent(/Routine/);
    expect(dialog).toHaveTextContent(/Ask the patient to choose/);
    expect(dialog).toHaveTextContent(/in your name/i);
    expect(server.called('POST /api/v1/orders')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Place order' }));
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
  });

  test('mobile_typed_twice_must_match', async () => {
    const user = userEvent.setup();
    const server = orderServer();
    renderAt('/orders/new');
    await fill(user, '9812340401', '9812340410');
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    expect(await screen.findByText('The two mobile numbers are not the same. Check the number with the patient.'))
      .toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(server.called('POST /api/v1/orders')).toHaveLength(0);
  });

  test('failed_review_focuses_the_first_error_and_says_so_near_the_button', async () => {
    // UX-16
    const user = userEvent.setup();
    orderServer();
    renderAt('/orders/new');
    await screen.findByLabelText(/Patient's full name/);
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    await waitFor(() => expect(screen.getByLabelText(/Patient's full name/)).toHaveFocus());
    expect(screen.getByText(/Some details are missing or wrong/)).toBeInTheDocument();
  });

  test('age_error_is_on_the_age_field', async () => {
    // UX-17
    const user = userEvent.setup();
    orderServer();
    renderAt('/orders/new');
    await user.type(await screen.findByLabelText(/Age in years/), '200');
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    const age = screen.getByLabelText(/Age in years/);
    await waitFor(() => expect(age).toHaveAttribute('aria-invalid', 'true'));
    expect(age).toHaveAccessibleDescription(/whole number of years/);
    expect(screen.getByLabelText(/Date of birth/)).toHaveAccessibleDescription(/date of birth or the age/i);
    expect(screen.getByRole('group', { name: /Sex/ })).toHaveAccessibleName(/required/);
  });

  test('future_birth_date_is_refused_on_the_field', async () => {
    // API-8
    const user = userEvent.setup();
    const server = orderServer();
    renderAt('/orders/new');
    await user.type(await screen.findByLabelText(/Patient's full name/), 'Meera Iyer');
    await user.type(screen.getByLabelText(/Date of birth/), '2099-01-01');
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    const birth = screen.getByLabelText(/Date of birth/);
    await waitFor(() => expect(birth).toHaveAttribute('aria-invalid', 'true'));
    expect(birth).toHaveAccessibleDescription(/cannot be in the future/);
    expect(birth).toHaveAttribute('max');
    expect(server.called('POST /api/v1/orders')).toHaveLength(0);
  });

  test('phone_refusal_lands_on_the_phone_field', async () => {
    // API-8 (mutant M16)
    const user = userEvent.setup();
    orderServer(DOCTOR_M, () => refusal(422, 'VALIDATION_ERROR', 'Not a mobile number', 'patient.phone'));
    renderAt('/orders/new');
    await fill(user);
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Place order' }));
    const phone = screen.getByLabelText(/Patient's mobile number/);
    await waitFor(() => expect(phone).toHaveAttribute('aria-invalid', 'true'));
    expect(phone).toHaveAccessibleDescription(/Not a mobile number/);
  });

  test('staff_sendability_names_the_picked_doctor', async () => {
    // API-13 (mutant M11)
    const user = userEvent.setup();
    const server = orderServer(STAFF_M, () => refusal(403, 'SENDER_NOT_SENDABLE', 'Cannot send'), {
      'GET /api/v1/members/me/sendability': () => json(200, { ok: false,
        reasons: ['DOCTOR_NOT_APPROVED'] } satisfies Schemas['SendabilityOut']),
    });
    renderAt('/orders/new');
    await user.selectOptions(await screen.findByLabelText(/Doctor the order is in the name of/), DOCTOR.id);
    await fill(user);
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Place order' }));
    await waitFor(() => expect(server.called('GET /api/v1/members/me/sendability')).toHaveLength(1));
    expect(server.called('GET /api/v1/members/me/sendability')[0]!.url).toContain(`doctor_id=${DOCTOR.id}`);
  });

  test('a_placed_order_is_confirmed_on_the_next_page', async () => {
    // UX-33: the order page itself is A12; until then the placed order is confirmed where the person lands.
    const user = userEvent.setup();
    orderServer();
    const { router } = renderAt('/orders/new');
    await fill(user);
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Place order' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/orders/${ORDER_ID}`));
    expect(await screen.findByText(/Order ABCD-1234 was placed/)).toBeInTheDocument();
  });
});

describe('the orders list', () => {
  function listServer(total: number, items: Schemas['OrderSummary'][] = []) {
    storeSession({ membershipId: DOCTOR_M.id });
    return fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'GET /api/v1/orders': (c: Seen) => {
        const q = new URL(c.url, 'http://x').searchParams;
        if (q.get('limit') === '1') return json(200, { items: [], total: 0, limit: 1, offset: 0 } satisfies Schemas['OrderPage']);
        const offset = Number(q.get('offset') ?? 0);
        return json(200, { items: offset < total ? items : [], total, limit: 50, offset } satisfies Schemas['OrderPage']);
      },
    });
  }

  test('refresh_past_the_end_returns_to_the_last_page', async () => {
    // API-9
    const user = userEvent.setup();
    const server = listServer(60, [{ id: ORDER_ID, short_ref: 'ABCD1234', patient_name: 'P', doctor: null, lab: null,
      status: 'SENT', status_changed_at: '2026-12-03T08:35:00Z', created_at: '2026-12-03T08:35:00Z', urgency: 'ROUTINE',
      attention: null, critical_unacknowledged: false, choice_mode: 'ASK_PATIENT', chosen_by: null, clinic_id: 'c1',
      order_kind: 'LAB' }]);
    renderAt('/orders');
    await user.click(await screen.findByRole('button', { name: 'Next page' }));
    await screen.findByText(/page 2 of 2/);
    server.on('GET /api/v1/orders', (c: Seen) => {
      const q = new URL(c.url, 'http://x').searchParams;
      if (q.get('limit') === '1') return json(200, { items: [], total: 0, limit: 1, offset: 0 } satisfies Schemas['OrderPage']);
      const offset = Number(q.get('offset') ?? 0);
      return json(200, { items: offset === 0 ? [{ id: ORDER_ID, short_ref: 'ABCD1234', patient_name: 'P', doctor: null,
        lab: null, status: 'SENT', status_changed_at: '2026-12-03T08:35:00Z', created_at: '2026-12-03T08:35:00Z',
        urgency: 'ROUTINE', attention: null, critical_unacknowledged: false, choice_mode: 'ASK_PATIENT', chosen_by: null,
        clinic_id: 'c1', order_kind: 'LAB' }] : [], total: 30, limit: 50, offset } satisfies Schemas['OrderPage']);
    });
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    // kills: an empty page 2 shown as "no orders" with no pager although total > 0.
    expect(await screen.findByText(/page 1 of 1/)).toBeInTheDocument();
  });

  test('new_order_link_looks_like_a_button', async () => {
    // UX-28: the class it uses is styled (every_class_name_used_is_defined checks the stylesheet).
    listServer(0);
    renderAt('/orders');
    expect((await screen.findAllByRole('link', { name: 'New order' })).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('link', { name: 'New order' }).some((a) => a.classList.contains('button'))).toBe(true);
  });
});

describe('the doctor-visibility switch (Y-4, UX-34)', () => {
  // Slices of the profile (MemberProfileOut, also the visibility answer): the settings page reads only these fields.
  function visServer(put: Handler, stored: () => boolean) {
    storeSession({ membershipId: CADMIN_M.id });
    return fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([CADMIN_M])),
      'GET /api/v1/members/me': () => json(200, { kind: 'CLINIC', verification_status: 'APPROVED', suspended: false,
        reverification_fields: [], doctors_see_all_clinic_orders: stored() } satisfies Partial<Schemas['MemberProfileOut']>),
      'PUT /api/v1/members/me/order-visibility': put,
      'GET /api/v1/members/me/doctors': () => json(200, { items: [] } satisfies Schemas['DoctorList']),
      'GET /api/v1/members/me/app-authorisations': () => json(200, { items: [] } satisfies Schemas['AuthorisationList']),
      'GET /api/v1/directory/apps': () => json(200, { items: [] } satisfies Schemas['DirectoryApps']),
    });
  }

  test('the_switch_asks_first_and_names_the_effect_then_says_saved', async () => {
    const user = userEvent.setup();
    let stored = false;
    const server = visServer(() => { stored = true; return json(200,
      { doctors_see_all_clinic_orders: true } satisfies Partial<Schemas['MemberProfileOut']>); }, () => stored);
    renderAt('/clinic/settings');
    await user.click(await screen.findByLabelText(/Every doctor of the clinic can see all its orders/));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent(/every doctor of the clinic will see all its orders/i);
    expect(server.called('PUT /api/v1/members/me/order-visibility')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: /Yes, change it/ }));
    expect(await screen.findByText(/Saved/)).toBeInTheDocument();
  });

  test('a_timed_out_visibility_change_shows_the_stored_value', async () => {
    const user = userEvent.setup();
    let stored = false;
    let reads = 0;
    // The server committed, then the answer was lost (a network failure after the commit).
    visServer(() => { stored = true; return Promise.reject(new TypeError('network')); }, () => { reads += 1; return stored; });
    renderAt('/clinic/settings');
    const box = await screen.findByLabelText(/Every doctor of the clinic can see all its orders/);
    await user.click(box);
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: /Yes, change it/ }));
    // kills: undoing on an unknown outcome (the box would say OFF while every doctor sees every order).
    expect(await screen.findByText(/could not confirm the change/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText(/Every doctor of the clinic can see all its orders/)).toBeChecked());
    expect(reads).toBeGreaterThanOrEqual(2);
  });

  test('the_box_shows_the_stored_answer_not_the_press', async () => {
    // mutant M2: the answer says OFF (someone else changed it meanwhile): the box shows OFF.
    const user = userEvent.setup();
    visServer(() => json(200, { doctors_see_all_clinic_orders: false } satisfies Partial<Schemas['MemberProfileOut']>),
      () => false);
    renderAt('/clinic/settings');
    await user.click(await screen.findByLabelText(/Every doctor of the clinic can see all its orders/));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: /Yes, change it/ }));
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(screen.getByLabelText(/Every doctor of the clinic can see all its orders/)).not.toBeChecked();
  });
});

describe('API keys (API-7, Y-3)', () => {
  function keysServer(create: Handler) {
    storeSession({ membershipId: CADMIN_M.id });
    let items: Schemas['MyKey'][] = [];
    return fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([CADMIN_M])),
      'GET /api/v1/members/me/api-keys': () => json(200, { items } satisfies Schemas['MyKeys']),
      'POST /api/v1/members/me/api-keys': (c) => {
        const out = create(c);
        items = [{ id: 'cccccccc-0000-4000-8000-000000000001', name: 'lab system', key_prefix: 'onk_pref1',
          created_at: '2026-12-01T08:35:00Z', last_used_at: null, revoked_at: null }];
        return out;
      },
    });
  }

  test('lost_answer_replay_reloads_and_offers_revoke', async () => {
    const user = userEvent.setup();
    let first = true;
    const server = keysServer(() => {
      if (first) { first = false; return Promise.reject(new TypeError('network')); }
      return refusal(409, 'IDEMPOTENT_REPLAY_HAS_SECRET', 'The key was made but its answer cannot be replayed');
    });
    renderAt('/settings/api-keys');
    await user.type(await screen.findByLabelText(/Name of the new key/), 'lab system');
    await user.click(screen.getByRole('button', { name: 'Create the key' }));
    await screen.findByText(/could not reach the service/);
    await user.click(screen.getByRole('button', { name: 'Create the key' }));
    expect(await screen.findByText(/was made, but its answer was lost/)).toBeInTheDocument();
    await waitFor(() => expect(server.called('GET /api/v1/members/me/api-keys').length).toBeGreaterThanOrEqual(2));
    expect(await screen.findByRole('button', { name: 'Revoke lab system' })).toBeInTheDocument();
    // A new press is a new intent (the old key would only ever answer 409 again).
    await user.click(screen.getByRole('button', { name: 'Create the key' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/api-keys')).toHaveLength(3));
    const keys = server.called('POST /api/v1/members/me/api-keys').map((c) => c.headers.get('Idempotency-Key'));
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[1]);
  });
});

describe('the shortlist (API-11)', () => {
  test('self_linked_admin_reaches_the_shortlist', async () => {
    storeSession({ membershipId: CADMIN_M.id });
    fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([CADMIN_M])),
      'GET /api/v1/lab-shortlist': () => refusal(403, 'NOT_A_DOCTOR', 'Only a doctor keeps a shortlist'),
      'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
    });
    renderAt('/clinic/shortlist');
    expect(await screen.findByRole('heading', { level: 1, name: 'Shortlist' })).toBeInTheDocument();
    expect(await screen.findByText(/Only a doctor of the clinic keeps a shortlist/)).toBeInTheDocument();
  });
});

describe('webhooks (API-13, mutant M21)', () => {
  test('replay_one_rereads_the_log', async () => {
    const user = userEvent.setup();
    storeSession({ membershipId: CADMIN_M.id });
    const id = 'dddddddd-0000-4000-8000-000000000001';
    const row: Schemas['DeliveryOut'] = { id, event_id: id, event_type: 'order.created', order_id: ORDER_ID, seq: 1,
      status: 'FAILED', attempts: 3, last_status_code: 500, last_error: 'HTTP_5XX', created_at: '2026-12-03T08:35:00Z',
      last_attempt_at: '2026-12-03T08:40:00Z', delivered_at: null, replay_count: 0 };
    const server = fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([CADMIN_M])),
      // A slice of the profile: the webhooks page reads only these two fields.
      'GET /api/v1/members/me': () => json(200, { webhook_url: 'https://lis.example/hooks',
        pending_webhook_url: null } satisfies Partial<Schemas['MemberProfileOut']>),
      'GET /api/v1/members/me/webhook-deliveries': () => json(200, { items: [row] } satisfies Schemas['DeliveryPage']),
      [`POST /api/v1/members/me/webhook-deliveries/${id}/replay`]: () => json(200, { ...row, status: 'PENDING',
        replay_count: 1 } satisfies Schemas['DeliveryOut']),
    });
    renderAt('/settings/webhooks');
    await user.click(await screen.findByRole('button', { name: 'Send delivery 1 again' }));
    await waitFor(() => expect(server.called('GET /api/v1/members/me/webhook-deliveries')).toHaveLength(2));
  });
});
