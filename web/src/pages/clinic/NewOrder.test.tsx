import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { CADMIN_M, DOCTOR_M, STAFF_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

function test_(code: string, name: string, components: string[] = [],
  over: Partial<Schemas['CatalogueTestOut']> = {}): Schemas['CatalogueTestOut'] {
  return { id: `t-${code}`, code, name, components, is_panel: components.length > 0, loinc_code: null,
    retired: false, specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED', ...over };
}
const CATALOGUE = [test_('CBC', 'Complete blood count', ['HB', 'WBC']), test_('HB', 'Haemoglobin'),
  test_('HBA1C', 'HbA1c'), test_('KFT', 'Kidney function test', ['NA', 'K', 'CREAT']),
  test_('ELECTROLYTES', 'Electrolytes', ['NA', 'K', 'CL'])];
const DOCTORS: Schemas['DoctorOut'][] = [
  { id: 'd0000000-0000-4000-8000-000000000001', full_name: 'Dr. Asha Rao', council: 'NMC', registration_number: 'N/1',
    hpr_id: null, has_login: true, is_active: true, verification_status: 'APPROVED', created_at: '2026-11-01T08:35:00Z' },
  { id: 'd0000000-0000-4000-8000-000000000002', full_name: 'Dr. Not Yet', council: 'NMC', registration_number: 'N/2',
    hpr_id: null, has_login: false, is_active: true, verification_status: 'PENDING', created_at: '2026-11-01T08:35:00Z' },
];
const ORDER_ID = '0d000000-0000-4000-8000-0000000000aa';
const LAB_ROW: Schemas['LabListItem'] = { lab_id: 'l1', name: 'Alpha Diagnostics', distance_km: 1.2, total_price_paise: 30000,
  total_price_rupees: '300.00', accredited: false, doctor_shortlisted: false,
  address: { line1: '5 Road', line2: null, city: 'Bengaluru', pincode: '560034' }, opening_hours: [],
  prices: [{ code: 'CBC', price_paise: 30000, price_rupees: '300.00' }] };

function created(): Schemas['OrderCreated'] {
  return { id: ORDER_ID, short_ref: 'ABCD1234', status: 'SENT', choice_mode: 'PATIENT_CHOSE_IN_CLINIC',
    chosen_by: 'PATIENT', lab_id: 'l1', suggested_lab_id: null, order_kind: 'LAB', created_at: '2026-12-03T08:35:00Z' };
}

function setup(m = DOCTOR_M, create: Handler = () => json(201, created())) {
  storeSession({ membershipId: m.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([m])),
    'GET /api/v1/catalogue/tests': () => json(200, { items: CATALOGUE,
      total: CATALOGUE.length } satisfies Schemas['CataloguePage']),
    'GET /api/v1/members/me/doctors': () => json(200, { items: DOCTORS } satisfies Schemas['DoctorList']),
    'GET /api/v1/lab-list': () => json(200, { items: [LAB_ROW], total: 1, limit: 20, offset: 0, sort: 'distance',
      radius_km: 10, tests: ['CBC'], location_approximate: false } satisfies Schemas['LabListOut']),
    'GET /api/v1/members/me/sendability': () => json(200, { ok: false,
      reasons: ['SUSPENDED', 'DOCTOR_NOT_APPROVED'] } satisfies Schemas['SendabilityOut']),
    [`GET /api/v1/orders/${ORDER_ID}`]: () => json(404, {}),
    'POST /api/v1/orders': create,
  });
}

type U = ReturnType<typeof userEvent.setup>;

async function fillPatient(user: U, opts: { age?: string; birth?: string } = { age: '38' }) {
  await user.type(await screen.findByLabelText(/Patient's full name/), 'Meera Iyer');
  await user.type(screen.getByLabelText(/Patient's mobile number/), '9876500101');
  await user.type(screen.getByLabelText(/Type the mobile number again/), '9876500101');
  await user.click(screen.getByRole('radio', { name: 'Female' }));
  if (opts.birth) await user.type(screen.getByLabelText(/Date of birth/), opts.birth);
  if (opts.age) await user.type(screen.getByLabelText(/Age in years/), opts.age);
}

async function pickTest(user: U, name: string) {
  await user.click(screen.getByRole('checkbox', { name: new RegExp(name) }));
}

async function chooseLabHere(user: U) {
  await user.click(screen.getByRole('radio', { name: /The patient chose a lab here/ }));
  await user.type(screen.getByLabelText(/Patient's pincode/), '560034');
  await user.click(screen.getByRole('button', { name: 'Show labs' }));
  await user.click(await screen.findByRole('radio', { name: /Alpha Diagnostics/ }));
}

async function fillAll(user: U) {
  await fillPatient(user);
  await pickTest(user, 'Complete blood count');
  await chooseLabHere(user);
}

// Web review r1 (Y-1): "Review order" checks and shows a summary; only "Place order" on the summary sends.
const review = () => screen.getByRole('button', { name: 'Review order' });
async function placeOrder(user: U) {
  await user.click(review());
  const dialog = await screen.findByRole('dialog', { name: 'Check the order before placing it' });
  await user.click(within(dialog).getByRole('button', { name: 'Place order' }));
}

describe('new order', () => {
  test('doctor_form_has_no_doctor_picker', async () => {
    const user = userEvent.setup();
    const server = setup(DOCTOR_M);
    renderAt('/orders/new');
    await fillAll(user);
    expect(screen.queryByLabelText(/Doctor the order is in the name of/)).toBeNull();
    await placeOrder(user);
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    const body = server.called('POST /api/v1/orders')[0]!.body as Record<string, unknown>;
    expect(body).not.toHaveProperty('doctor_id');
    expect(body).toEqual({ order_kind: 'LAB', patient: { full_name: 'Meera Iyer', phone: '9876500101', sex: 'FEMALE',
      age_years: 38 }, tests: ['CBC'], urgency: 'ROUTINE',
      lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: 'l1', patient_agreed: false } });
  });

  test('staff_must_pick_the_doctor', async () => {
    const user = userEvent.setup();
    const server = setup(STAFF_M);
    renderAt('/orders/new');
    await fillAll(user);
    const doctor = screen.getByLabelText(/Doctor the order is in the name of/);
    expect([...doctor.querySelectorAll('option')].map((o) => o.textContent)).not.toContain('Dr. Not Yet');
    await user.click(review());
    expect(await screen.findByText('Choose the doctor the order is in the name of.')).toBeInTheDocument();
    expect(server.called('POST /api/v1/orders')).toHaveLength(0);
    await user.selectOptions(doctor, DOCTORS[0]!.id);
    await placeOrder(user);
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    expect((server.called('POST /api/v1/orders')[0]!.body as { doctor_id: string }).doctor_id).toBe(DOCTORS[0]!.id);
  });

  test('admins_pick_the_doctor_too', async () => {
    setup(CADMIN_M);
    renderAt('/orders/new');
    expect(await screen.findByLabelText(/Doctor the order is in the name of/)).toBeInTheDocument();
  });

  test('birth_date_or_age_exactly_one', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/orders/new');
    await fillPatient(user, { age: '38', birth: '1988-04-02' });
    await pickTest(user, 'Complete blood count');
    await chooseLabHere(user);
    await user.click(review());
    expect(await screen.findByText('Give the date of birth OR the age, not both.')).toBeInTheDocument();
    await user.clear(screen.getByLabelText(/Age in years/));
    await user.clear(screen.getByLabelText(/Date of birth/));
    await user.click(review());
    expect(await screen.findByText('Give the date of birth or the age.')).toBeInTheDocument();
    expect(server.called('POST /api/v1/orders')).toHaveLength(0);
    await user.type(screen.getByLabelText(/Date of birth/), '1988-04-02');
    await placeOrder(user);
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    const patient = (server.called('POST /api/v1/orders')[0]!.body as { patient: Record<string, unknown> }).patient;
    expect(patient.birth_date).toBe('1988-04-02');
    expect(patient).not.toHaveProperty('age_years');
  });

  test('urgency_chosen_in_words_with_icon', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/orders/new');
    await fillAll(user);
    const urgent = screen.getByRole('radio', { name: /Urgent/ });
    expect(urgent.closest('label')!.querySelector('svg')).not.toBeNull();
    expect(screen.getByRole('radio', { name: /Routine/ })).toBeChecked();
    await user.click(urgent);
    await placeOrder(user);
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    expect((server.called('POST /api/v1/orders')[0]!.body as { urgency: string }).urgency).toBe('URGENT');
  });

  test('component_in_panel_and_panels_overlap_name_the_tests', async () => {
    const user = userEvent.setup();
    setup();
    renderAt('/orders/new');
    await screen.findByRole('checkbox', { name: /Complete blood count/ });
    await pickTest(user, 'Complete blood count');
    await pickTest(user, 'Haemoglobin');
    expect(await screen.findByText('Haemoglobin is already part of Complete blood count. Remove one of them.'))
      .toBeInTheDocument();
    await pickTest(user, 'Haemoglobin');
    await pickTest(user, 'Kidney function test');
    await pickTest(user, 'Electrolytes');
    expect(await screen.findByText(/Kidney function test and Electrolytes contain the same tests/)).toBeInTheDocument();
    expect(review()).toBeDisabled();
  });

  test('retired_test_refused', async () => {
    const user = userEvent.setup();
    setup(DOCTOR_M, () => refusal(409, 'TEST_RETIRED', 'A test on this order has been retired from the catalogue', 'tests'));
    renderAt('/orders/new');
    await fillAll(user);
    await placeOrder(user);
    const message = await screen.findByText('A test on this order has been retired from the catalogue');
    expect(message.closest('fieldset')).toHaveAccessibleName(/Tests/);
  });

  test('note_identifier_in_text_shown_on_the_note_field', async () => {
    const user = userEvent.setup();
    setup(DOCTOR_M, () => refusal(422, 'IDENTIFIER_IN_TEXT', 'Do not type a phone or Aadhaar number here', 'clinical_note'));
    renderAt('/orders/new');
    await fillAll(user);
    await user.type(screen.getByLabelText(/Note for the lab/), 'call 98765 00101');
    await placeOrder(user);
    const note = screen.getByLabelText(/Note for the lab/);
    await waitFor(() => expect(note).toHaveAttribute('aria-invalid', 'true'));
    expect(note).toHaveAccessibleDescription(/Do not type a phone or Aadhaar number here/);
  });

  test('phone_must_be_10_indian_digits', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/orders/new');
    await user.type(await screen.findByLabelText(/Patient's mobile number/), '12345');
    await user.click(review());
    expect(await screen.findByText('Enter the patient\'s 10-digit Indian mobile number.')).toBeInTheDocument();
    expect(server.called('POST /api/v1/orders')).toHaveLength(0);
  });

  test('three_lab_choice_modes_and_agreed_tick_only_for_preselected', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/orders/new');
    await fillPatient(user);
    await pickTest(user, 'Complete blood count');
    await user.click(screen.getByRole('radio', { name: /The patient chose a lab here/ }));
    expect(screen.queryByLabelText(/The patient agreed to this lab/)).toBeNull();
    await user.click(screen.getByRole('radio', { name: /The doctor suggests a lab/ }));
    expect(screen.getByLabelText(/The patient agreed to this lab/)).toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: /Ask the patient to choose/ }));
    expect(screen.queryByLabelText(/The patient agreed to this lab/)).toBeNull();
    expect(screen.queryByLabelText(/Patient's pincode/)).toBeNull();
    await placeOrder(user);
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    expect((server.called('POST /api/v1/orders')[0]!.body as { lab_choice: unknown }).lab_choice)
      .toEqual({ mode: 'ASK_PATIENT', patient_agreed: false });
    // the suggestion with the tick
    await act(async () => undefined);
  });

  test('preselected_with_the_tick_sends_patient_agreed', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/orders/new');
    await fillPatient(user);
    await pickTest(user, 'Complete blood count');
    await user.click(screen.getByRole('radio', { name: /The doctor suggests a lab/ }));
    await user.type(screen.getByLabelText(/Patient's pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    await user.click(await screen.findByRole('radio', { name: /Alpha Diagnostics/ }));
    await user.click(screen.getByLabelText(/The patient agreed to this lab/));
    await placeOrder(user);
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    expect((server.called('POST /api/v1/orders')[0]!.body as { lab_choice: unknown }).lab_choice)
      .toEqual({ mode: 'DOCTOR_PRESELECTED', lab_id: 'l1', patient_agreed: true });
  });

  test('a_lab_mode_needs_a_lab', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/orders/new');
    await fillPatient(user);
    await pickTest(user, 'Complete blood count');
    await user.click(screen.getByRole('radio', { name: /The patient chose a lab here/ }));
    await user.click(review());
    expect(await screen.findByText('Choose the lab from the list.')).toBeInTheDocument();
    expect(server.called('POST /api/v1/orders')).toHaveLength(0);
  });

  test('double_click_places_one_order', async () => {
    const user = userEvent.setup();
    let release: () => void = () => undefined;
    const server = setup(DOCTOR_M, () => new Promise<Response>((ok) => { release = () => ok(json(201, created())); }));
    renderAt('/orders/new');
    await fillAll(user);
    await user.click(review());
    const button = within(await screen.findByRole('dialog')).getByRole('button', { name: 'Place order' });
    await user.dblClick(button);
    await user.click(button);
    release();
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    expect(server.called('POST /api/v1/orders')[0]!.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('a_retry_after_a_network_failure_reuses_the_key', async () => {
    const user = userEvent.setup();
    let first = true;
    const server = setup(DOCTOR_M, () => {
      if (first) { first = false; return Promise.reject(new TypeError('network')); }
      return json(201, created());
    });
    renderAt('/orders/new');
    await fillAll(user);
    await placeOrder(user);
    // The failure is said INSIDE the review dialog, which stays open for the retry (Y-7).
    const dialog = screen.getByRole('dialog');
    await within(dialog).findByText(/could not reach the service/);
    await user.click(within(dialog).getByRole('button', { name: 'Place order' }));
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(2));
    const [a, b] = server.called('POST /api/v1/orders');
    expect(a!.headers.get('Idempotency-Key')).toBe(b!.headers.get('Idempotency-Key'));
  });

  test('sender_not_sendable_shows_the_reasons', async () => {
    const user = userEvent.setup();
    setup(DOCTOR_M, () => refusal(403, 'SENDER_NOT_SENDABLE', 'This order cannot be sent now: SUSPENDED'));
    renderAt('/orders/new');
    await fillAll(user);
    await placeOrder(user);
    const alert = await screen.findByText(/This order cannot be sent now/);
    const box = alert.closest('[role="alert"]')!;
    expect(await within(box as HTMLElement).findByText(/membership is suspended/)).toBeInTheDocument();
    expect(within(box as HTMLElement).getByText(/doctor is not yet verified/)).toBeInTheDocument();
  });

  test('created_order_opens_its_detail', async () => {
    const user = userEvent.setup();
    setup();
    const { router } = renderAt('/orders/new');
    await fillAll(user);
    await placeOrder(user);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/orders/${ORDER_ID}`));
  });

  test('leaving_a_dirty_form_warns', async () => {
    const user = userEvent.setup();
    setup();
    const { router } = renderAt('/orders/new');
    await user.type(await screen.findByLabelText(/Patient's full name/), 'Meera');
    await act(async () => { await router.navigate('/orders'); });
    expect(await screen.findByRole('dialog', { name: 'Leave without saving?' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/orders/new');
  });

  test('new_order_form_is_axe_clean', async () => {
    const user = userEvent.setup();
    setup(STAFF_M);
    const { container } = renderAt('/orders/new');
    await fillAll(user);
    await expectNoAxeViolations(container);
  });
});

describe('web review r2 (API2-9): a lost answer, then an edit', () => {
  test('timeout_then_edit_warns_before_a_second_order', async () => {
    const user = userEvent.setup();
    let n = 0;
    const server = setup(DOCTOR_M, () => {
      n += 1;
      return n === 1 ? json(503, { detail: { code: 'UNAVAILABLE', message: 'x', field: null } }) : json(201, created());
    });
    renderAt('/orders/new');
    await fillAll(user);
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Place order' }));
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    // Back to the form, fix a typo, place again: the server may already hold the first order.
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Go back and change' }));
    await user.type(screen.getByLabelText(/Patient's full name/), 'n');
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Place order' }));
    // kills: a silent second order under a new key
    expect(await within(dialog).findByText(/We could not confirm whether the first order was placed/)).toBeInTheDocument();
    expect(within(dialog).getByRole('link', { name: 'Check the orders list' })).toHaveAttribute('href', '/orders');
    expect(server.called('POST /api/v1/orders')).toHaveLength(1);
    await user.click(within(dialog).getByRole('button', { name: 'Place order' }));
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(2));
    const [a, b] = server.called('POST /api/v1/orders');
    expect(b!.headers.get('Idempotency-Key')).not.toBe(a!.headers.get('Idempotency-Key'));
  });

  test('restoring_the_lost_body_after_a_refused_edit_reuses_its_key', async () => {
    // Web review r3 (API3-6): order A's answer is lost (it may exist); the edited order B is refused (422); the person
    // restores A exactly — it goes under A's FIRST key, so a landed A is replayed by the server, never made twice.
    const user = userEvent.setup();
    let n = 0;
    const server = setup(DOCTOR_M, () => {
      n += 1;
      if (n === 1) return json(503, { detail: { code: 'UNAVAILABLE', message: 'x', field: null } });
      if (n === 2) return refusal(422, 'VALIDATION_ERROR', 'The name is not accepted', null);
      return json(201, created());
    });
    renderAt('/orders/new');
    await fillAll(user);
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Place order' }));
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(1));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Go back and change' }));
    await user.type(screen.getByLabelText(/Patient's full name/), 'n');
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    let dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Place order' }));          // held once (the warning)
    await within(dialog).findByText(/We could not confirm whether the first order was placed/);
    await user.click(within(dialog).getByRole('button', { name: 'Place order' }));          // B, deliberately: refused
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(2));
    await within(dialog).findByText('The name is not accepted');
    await user.click(within(dialog).getByRole('button', { name: 'Go back and change' }));
    await user.type(screen.getByLabelText(/Patient's full name/), '{Backspace}');          // A again, exactly
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Place order' }));
    await waitFor(() => expect(server.called('POST /api/v1/orders')).toHaveLength(3));
    const [a, , again] = server.called('POST /api/v1/orders');
    expect(again!.body).toEqual(a!.body);
    expect(again!.headers.get('Idempotency-Key')).toBe(a!.headers.get('Idempotency-Key'));
  });
});
