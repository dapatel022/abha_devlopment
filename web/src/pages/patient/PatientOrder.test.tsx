import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { patientLab, patientOrder, storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

// Deliberately out of name AND price order: the page must keep the server's order (W-8).
const ROWS = [patientLab('l3', 'Zeta Labs', 0.8, 90000), patientLab('l1', 'Alpha Diagnostics', 1.4, 30000),
  patientLab('l2', 'Midway Pathology', 2.25, 60000)];

function listOf(items: Schemas['PatientListItem'][], over: Partial<Schemas['PatientLabList']> = {}) {
  return { items, total: items.length, limit: 20, offset: 0, sort: 'distance', radius_km: 10, location_approximate: false,
    name_search_within_radius: false, ...over };
}

function open(order = patientOrder(), extra: Parameters<typeof fakeServer>[0] = {}) {
  storePatientSession();
  const server = fakeServer({
    'GET /api/v1/patient/order': () => json(200, order),
    'GET /api/v1/patient/order/labs': () => json(200, listOf(ROWS)),
    ...extra,
  });
  const utils = renderAt('/o');
  return { server, ...utils };
}

async function showLabs(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText(/Your pincode/), '560034');
  await user.click(screen.getByRole('button', { name: 'Show labs' }));
  await screen.findByText('Zeta Labs');
}

describe('the patient order', () => {
  test('order_reference_shown', async () => {
    open();
    expect(await screen.findByText('Order reference:')).toBeInTheDocument();
    expect(screen.getByText('0A0A-0A0A')).toBeInTheDocument();
    expect(screen.getByTestId('patient-status')).toHaveTextContent('Waiting for you to choose a lab');
    // B2: who ordered, in the API's words, then the clinic.
    expect(screen.getByTestId('ordered-by')).toHaveTextContent('Ordered by Dr Asha Rao · Sunrise Clinic');
  });

  test('suggestion_text_shown_verbatim', async () => {
    const user = userEvent.setup();
    const suggested = { id: 'l9', name: 'Hill Lab', address: { line1: '1 Hill', line2: null, city: 'Pune', pincode: '411001' },
      opening_hours: [] };
    const order = patientOrder({ status: 'AWAITING_PATIENT_CONFIRMATION', choice_mode: 'DOCTOR_PRESELECTED',
      can_confirm_suggestion: true, suggestion: { text: 'Dr. Asha Rao suggests Hill Lab', lab: suggested } });
    const { server } = open(order, { 'POST /api/v1/patient/order/confirm': () => json(200, { ...order, status: 'SENT',
      suggestion: null, lab: suggested, can_confirm_suggestion: false, can_choose_lab: true, can_decide_later: false,
      prices: [{ code: 'CBC', price_paise: 30000, price_rupees: '300.00' }],
      total_price_rupees: '300.00' } satisfies Schemas['PatientOrderOut']) });
    expect(await screen.findByRole('heading', { name: 'Dr. Asha Rao suggests Hill Lab' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Yes, use this lab' }));
    await waitFor(() => expect(server.called('POST /api/v1/patient/order/confirm')).toHaveLength(1));
    expect(await screen.findByTestId('patient-status')).toHaveTextContent('Sent to the lab');
    expect(screen.getByRole('heading', { name: 'Your lab' })).toBeInTheDocument();
    expect(screen.getAllByText('₹300.00').length).toBeGreaterThan(0);
  });

  test('actions_follow_the_can_flags', async () => {
    open(patientOrder({ status: 'ACCEPTED', can_choose_lab: false, can_decide_later: false, can_cancel: false,
      can_confirm_suggestion: false }));
    await screen.findByTestId('patient-status');
    expect(screen.queryByRole('heading', { name: 'Choose a lab' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Decide at the lab/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Cancel this order' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Yes, use this lab' })).toBeNull();
  });

  test('notice_shown_when_paused', async () => {
    const notice = 'Sunrise Clinic cannot send orders right now. Ask them what to do.';
    open(patientOrder({ notice, can_choose_lab: false, can_decide_later: false }));
    expect(await screen.findByText(notice)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Choose a lab' })).toBeNull();
  });

  test('ordered_through_shown_instead_of_a_doctor', async () => {
    open(patientOrder({ doctor_name: null, clinic_name: null, ordered_through: 'Health Sathi',
      ordered_by_text: 'Ordered through Health Sathi', ask_about_text: 'the app you ordered through' }));
    expect(await screen.findByText('Ordered through Health Sathi')).toBeInTheDocument();
    expect(screen.queryByText(/Dr Asha Rao/)).toBeNull();
  });

  test('lab_rows_render_in_the_servers_order', async () => {
    const user = userEvent.setup();
    open();
    await showLabs(user);
    expect(screen.getAllByTestId('lab-name').map((n) => n.textContent))
      .toEqual(['Zeta Labs', 'Alpha Diagnostics', 'Midway Pathology']);
  });

  test('price_sort_uses_the_server_param', async () => {
    const user = userEvent.setup();
    const { server } = open();
    await showLabs(user);
    await user.click(screen.getByRole('radio', { name: 'Lowest price first' }));
    await waitFor(() => expect(server.called('GET /api/v1/patient/order/labs')).toHaveLength(2));
    const url = new URL(server.called('GET /api/v1/patient/order/labs')[1]!.url, 'http://x');
    expect(url.searchParams.get('sort')).toBe('price');
    expect(url.searchParams.get('pincode')).toBe('560034');
    // The server's answer (same rows here) is rendered as it came — no client re-sort by price.
    expect(screen.getAllByTestId('lab-name').map((n) => n.textContent))
      .toEqual(['Zeta Labs', 'Alpha Diagnostics', 'Midway Pathology']);
  });

  test('lab_rows_show_km_prices_and_opening_hours', async () => {
    const user = userEvent.setup();
    open();
    await showLabs(user);
    const row = screen.getByText('Midway Pathology').closest('li')!;
    expect(within(row).getByText('2.3 km')).toBeInTheDocument();
    expect(within(row).getByText('₹600.00')).toBeInTheDocument();
    expect(within(row).getByText(/Mon 08:00–20:00/)).toBeInTheDocument();
    expect(within(row).getByText('Complete blood count')).toBeInTheDocument();
  });

  test('lab_list_has_no_doctor_marks_and_says_name_search_is_within_the_radius', async () => {
    const user = userEvent.setup();
    const { server } = open(patientOrder(), {
      'GET /api/v1/patient/order/labs': () => json(200, listOf([{ ...ROWS[0]!, doctor_shortlisted: true } as never],
        { name_search_within_radius: true, radius_km: 10 })),
    });
    await user.type(await screen.findByLabelText(/Your pincode/), '560034');
    await user.type(screen.getByLabelText(/Part of the lab's name/), 'Zeta');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    expect(await screen.findByText('The name was searched only among labs within 10 km.')).toBeInTheDocument();
    expect(screen.queryByText(/shortlist/i)).toBeNull();
    expect(new URL(server.called('GET /api/v1/patient/order/labs')[0]!.url, 'http://x').searchParams.get('name')).toBe('Zeta');
  });

  test('use_my_location_uses_lat_lon', async () => {
    const user = userEvent.setup();
    vi.stubGlobal('navigator', { ...navigator, geolocation: { getCurrentPosition: (ok: PositionCallback) =>
      ok({ coords: { latitude: 12.93521, longitude: 77.62449 } } as GeolocationPosition) } });
    const { server } = open();
    await user.click(await screen.findByRole('button', { name: 'Use my location instead' }));
    await screen.findByText('Zeta Labs');
    const url = new URL(server.called('GET /api/v1/patient/order/labs')[0]!.url, 'http://x');
    // Rounded to about 1 km before it leaves the phone (web review r1, Y-14 / SEC-3).
    expect(url.searchParams.get('lat')).toBe('12.94');
    expect(url.searchParams.get('lon')).toBe('77.62');
    expect(url.searchParams.get('pincode')).toBeNull();
  });

  test('choosing_a_lab_confirms_then_sends', async () => {
    const user = userEvent.setup();
    const sent = patientOrder({ status: 'SENT', chosen_by: 'PATIENT', can_decide_later: false,
      lab: { id: 'l1', name: 'Alpha Diagnostics', address: ROWS[1]!.address, opening_hours: [] } });
    const { server } = open(patientOrder(), { 'POST /api/v1/patient/order/choose': () => json(200, sent) });
    await showLabs(user);
    await user.click(screen.getByRole('button', { name: 'Choose Alpha Diagnostics' }));
    const dialog = await screen.findByRole('dialog', { name: 'Send your order to Alpha Diagnostics?' });
    expect(server.called('POST /api/v1/patient/order/choose')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, send it' }));
    await waitFor(() => expect(server.called('POST /api/v1/patient/order/choose')).toHaveLength(1));
    const call = server.called('POST /api/v1/patient/order/choose')[0]!;
    expect(call.body).toEqual({ lab_id: 'l1' });
    expect(call.headers.get('X-Patient-Token')).toMatch(/^onps_/);
    expect(await screen.findByTestId('patient-status')).toHaveTextContent('Sent to the lab');
  });

  test('decide_later_shows_the_lab_code_labelled_distinctly', async () => {
    const user = userEvent.setup();
    const { server } = open(patientOrder(), { 'POST /api/v1/patient/order/decide-later': () => json(200, {
      order_code: 'K7M2Q9TX', status: 'AWAITING_PATIENT_CHOICE' } satisfies Schemas['CodeOut']) });
    await screen.findByRole('button', { name: 'Decide at the lab instead' });
    // The page reads the order again after the code (API-25): the stored order now has its code.
    server.on('GET /api/v1/patient/order', () => json(200, patientOrder({ code_active: true })));
    await user.click(screen.getByRole('button', { name: 'Decide at the lab instead' }));
    expect(await screen.findByText('Code to show at the lab:')).toBeInTheDocument();
    expect(screen.getByText('K7M2-Q9TX')).toBeInTheDocument();
    expect(screen.getByText('Order reference:')).toBeInTheDocument();   // the reference keeps its own label
    expect(await screen.findByRole('button', { name: 'Give me a new code' })).toBeInTheDocument();
  });

  test('cancel_confirms', async () => {
    const user = userEvent.setup();
    const { server } = open(patientOrder(), { 'POST /api/v1/patient/order/cancel': () => json(200, patientOrder({
      status: 'CANCELLED', can_cancel: false, can_choose_lab: false, can_decide_later: false })) });
    await user.click(await screen.findByRole('button', { name: 'Cancel this order' }));
    const dialog = screen.getByRole('dialog', { name: 'Cancel this order?' });
    await user.click(within(dialog).getByRole('button', { name: 'Go back' }));
    expect(server.called('POST /api/v1/patient/order/cancel')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: 'Cancel this order' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, cancel the order' }));
    await waitFor(() => expect(server.called('POST /api/v1/patient/order/cancel')).toHaveLength(1));
    expect(await screen.findByText('This order is cancelled.')).toBeInTheDocument();
  });

  test('hindi_lab_name_renders_fully', async () => {
    const user = userEvent.setup();
    const hindi = 'श्री साईं पैथोलॉजी लैब';
    open(patientOrder(), { 'GET /api/v1/patient/order/labs': () => json(200, listOf([patientLab('lh', hindi, 1, 40000)])) });
    await user.type(await screen.findByLabelText(/Your pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    const name = await screen.findByTestId('lab-name');
    expect(name.textContent).toBe(hindi);
    expect(name).toHaveAttribute('dir', 'auto');
  });

  test('end_visit_forgets_the_session', async () => {
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole('button', { name: 'Close my order on this phone' }));
    expect(await screen.findByRole('heading', { name: 'Your visit has ended' })).toBeInTheDocument();
    expect(sessionStorage.getItem('onp.session')).toBeNull();
    expect(screen.queryByText('Complete blood count')).toBeNull();
  });

  test('order_page_is_axe_clean', async () => {
    const user = userEvent.setup();
    const { container } = open();
    await showLabs(user);
    await expectNoAxeViolations(container);
  });
});
