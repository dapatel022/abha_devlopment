/** Web review round 2 — the patient's pages: Z-1 (unflagged values), Z-2 (corrected/withdrawn values next to the PDF),
 *  Z-9 (never a button the page does not have; what to do when no text comes), Z-10 (server time after a reload). */
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { resetServerClock } from '../../api/client';
import type { Schemas } from '../../api/types';
import { formatIST } from '../../format/time';
import { LINK, PATIENT_HEADER, PATIENT_TEST_NAMES, apiShaped, arriveWithLink, patientOrder, patientValue,
  storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler } from '../../test/server';

afterEach(() => {
  vi.unstubAllGlobals(); vi.useRealTimers(); resetServerClock(); window.history.replaceState(null, '', '/');
});

const ORDER = patientOrder({ status: 'COMPLETED', results_available: true, can_choose_lab: false,
  can_decide_later: false, can_cancel: false, lab: { id: 'l1', name: 'City Lab', opening_hours: [],
    address: { line1: '5 Road', line2: null, city: 'Bengaluru', pincode: '560034' } } });
const V1 = 'aaaaaaaa-0000-4000-8000-0000000000r1';
const V2 = 'aaaaaaaa-0000-4000-8000-0000000000r2';
const V3 = 'aaaaaaaa-0000-4000-8000-0000000000r3';
const NAMES = { ...PATIENT_TEST_NAMES, NA: 'Sodium', LFT: 'Liver function test', ALT: 'ALT (SGPT)' };
const NOT_MARKED = 'The lab did not mark this value — ask your doctor what it means.';

function report(over: Partial<Schemas['PatientReportOut']> = {}): Schemas['PatientReportOut'] {
  return { id: V1, version: 1, tests: ['K'], critical: false, created_at: '2026-12-02T08:35:00Z',
    values: [patientValue({ test_code: 'K', value_quantity: '4.1', unit: 'mmol/L', reference_low: '3.5',
      reference_high: '5.0', flag: 'NORMAL' })], correction: null, corrected_later: [], ...over };
}

function results(reports: Schemas['PatientReportOut'][], over: Partial<Schemas['PatientResultsOut']> = {}) {
  return apiShaped({ order_id: ORDER.id, status: 'COMPLETED', tests_reported: ['K', 'NA'], tests_pending: [],
    tests_not_performed: [], complete: true, reports, critical_notice: null, patient: PATIENT_HEADER,
    test_names: NAMES, ...over } satisfies Schemas['PatientResultsOut']);
}

function openResults(r: Schemas['PatientResultsOut'], extra: Record<string, Handler> = {}) {
  storePatientSession();
  const server = fakeServer({
    'GET /api/v1/patient/order': () => json(200, ORDER),
    'GET /api/v1/patient/order/results': () => json(200, r),
    'GET /api/v1/patient/order/abha': () => json(200, { can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
      decision: null, recorded_at: null, publish_status: null, message: 'No ABHA.', abha_mask: null,
      abha_address_mask: null, abha_verified: false } satisfies Schemas['AbhaOut']),
    ...extra,
  });
  renderAt('/o');
  return server;
}

function fetchCalls(server: ReturnType<typeof fakeServer>, route: string): number {
  return server.called(route).length;
}

describe('Z-1: an unflagged value never claims a range status', () => {
  test('unflagged_value_outside_its_range_never_says_within_range', async () => {
    openResults(results([report({ values: [patientValue({ test_code: 'K', value_quantity: '7.2', unit: 'mmol/L',
      reference_low: '3.5', reference_high: '5.0', flag: null })] })]));
    const v = await screen.findByTestId(`value-${V1}-K`);
    expect(v).toHaveTextContent('7.2 mmol/L');
    expect(v).toHaveTextContent('3.5 to 5.0 mmol/L');
    expect(v).not.toHaveTextContent(/within/i);
    expect(v).toHaveTextContent(NOT_MARKED);
  });

  test('unflagged_value_never_claims_a_range_status', async () => {
    openResults(results([report({ tests: ['K', 'NA', 'HBA1C'], values: [
      patientValue({ test_code: 'K', value_quantity: '4.1', flag: null }),
      patientValue({ test_code: 'NA', value_quantity: '120', reference_low: null, reference_high: null,
        reference_text: 'See the PDF', flag: null }),
      patientValue({ test_code: 'HBA1C', value_quantity: '5.1', reference_low: null, reference_high: null,
        reference_text: null, flag: null }),
    ] })], { tests_reported: ['K', 'NA', 'HBA1C'] }));
    for (const code of ['K', 'NA', 'HBA1C']) {
      const v = await screen.findByTestId(`value-${V1}-${code}`);
      expect(v).not.toHaveTextContent(/within|higher|lower|normal|usual range|expect/i);
      expect(v).toHaveTextContent(NOT_MARKED);
    }
  });

  test('only_the_labs_normal_flag_says_within_its_usual_range', async () => {
    openResults(results([report()]));
    const v = await screen.findByTestId(`value-${V1}-K`);
    expect(v).toHaveTextContent("Within the lab's usual range");
    expect(v).not.toHaveTextContent(NOT_MARKED);
  });
});

describe('Z-2: a corrected or withdrawn value is named next to the PDF that still prints it', () => {
  // The API's real shape: v1 (K) was withdrawn, so the patient no longer gets it; v2 is the final cumulative report —
  // it REPEATED K (so it carries no K value) and added NA. The PDF of v2 still prints the withdrawn K.
  test('cumulative_report_warns_about_a_withdrawn_repeated_value_next_to_its_pdf', async () => {
    const v2 = report({ id: V2, version: 2, tests: ['K', 'NA'], created_at: '2026-12-02T10:00:00Z',
      values: [patientValue({ test_code: 'NA', value_quantity: '139', unit: 'mmol/L', flag: 'NORMAL' })],
      corrected_later: [{ test: 'K', change: 'WITHDRAWN', corrected_on: '2026-12-03T05:00:00Z', correction_report_id: null }] });
    openResults(results([v2]));
    const article = (await screen.findByTestId(`value-${V2}-NA`)).closest('article')!;
    const warning = within(article).getByText(
      'This PDF also prints Potassium, which was withdrawn on 3 Dec 2026 — ignore that value in the PDF.');
    // Beside "Get the report PDF": in the same box as the button.
    const pdf = within(article).getByRole('button', { name: 'Get the report PDF' });
    expect(warning.closest('[data-testid="pdf-box"]')).toBe(pdf.closest('[data-testid="pdf-box"]'));
    expect(warning.closest('[data-testid="pdf-box"]')).not.toBeNull();
    // The value of another test (NA) is not marked.
    expect(screen.getByTestId(`value-${V2}-NA`)).not.toHaveTextContent(/Withdrawn|Corrected/);
  });

  test('withdrawn_mark_without_a_date_reads_cleanly', async () => {
    const v2 = report({ id: V2, version: 2, tests: ['K', 'NA'],
      values: [patientValue({ test_code: 'NA', value_quantity: '139', unit: 'mmol/L', flag: 'NORMAL' })],
      corrected_later: [{ test: 'K', change: 'WITHDRAWN', corrected_on: null, correction_report_id: null }] });
    openResults(results([v2]));
    const article = (await screen.findByTestId(`value-${V2}-NA`)).closest('article')!;
    expect(within(article).getByText('This PDF also prints Potassium, which was later withdrawn — ignore that value in the PDF.'))
      .toBeInTheDocument();
    expect(article).not.toHaveTextContent(/on\s+—|on {2}|withdrawn on —/);
  });

  test('cumulative_report_names_the_corrected_test_and_the_newer_version', async () => {
    // v1 (K 6.9) was corrected by v3 (K 4.1, the current holder); v2 repeated K and still prints 6.9.
    const v2 = report({ id: V2, version: 2, tests: ['K', 'NA'],
      values: [patientValue({ test_code: 'NA', value_quantity: '139', unit: 'mmol/L', flag: 'NORMAL' })],
      corrected_later: [{ test: 'K', change: 'CORRECTED', corrected_on: '2026-12-04T05:00:00Z', correction_report_id: V3 }] });
    const v3 = report({ id: V3, version: 3, created_at: '2026-12-04T05:00:00Z',
      correction: { corrected_on: '2026-12-04T05:00:00Z', reason: 'VALUE_ERROR', text: 'A value was corrected.' } });
    openResults(results([v2, v3]));
    const article = (await screen.findByTestId(`value-${V2}-NA`)).closest('article')!;
    expect(within(article).getByText(
      'This PDF also prints Potassium, which was corrected on 4 Dec 2026 — see report version 3.')).toBeInTheDocument();
    // The newer value itself carries no mark.
    expect(screen.getByTestId(`value-${V3}-K`)).not.toHaveTextContent(/Corrected|Withdrawn/);
  });

  test('a_panel_part_carries_its_panels_withdrawn_mark', async () => {
    // A report covering ONE panel: its parts (HB, WBC — their own codes) belong to it.
    const r = report({ tests: ['CBC'], values: [
      patientValue({ test_code: 'HB', value_quantity: '13.1', unit: 'g/dL', flag: 'NORMAL' }),
      patientValue({ test_code: 'WBC', value_quantity: '7.2', unit: '10^9/L', flag: 'NORMAL' }),
    ], corrected_later: [{ test: 'CBC', change: 'WITHDRAWN', corrected_on: '2026-12-03T05:00:00Z', correction_report_id: null }] });
    openResults(results([r], { tests_reported: ['CBC'] }));
    expect(await screen.findByTestId(`value-${V1}-HB`)).toHaveTextContent('Withdrawn — ignore this value');
    expect(screen.getByTestId(`value-${V1}-WBC`)).toHaveTextContent('Withdrawn — ignore this value');
    expect(screen.getByTestId(`value-${V1}-HB`)).not.toHaveTextContent("Within the lab's usual range");
  });

  test('a_mark_never_lands_on_another_tests_value', async () => {
    // Two tests on the report: CBC was repeated (no values here), LFT's part ALT is this report's own value. The part
    // cannot be told apart without the catalogue — it is never marked; the report-level line names CBC.
    const r = report({ tests: ['CBC', 'LFT'], values: [
      patientValue({ test_code: 'ALT', value_quantity: '30', unit: 'U/L', flag: 'NORMAL' }),
    ], corrected_later: [{ test: 'CBC', change: 'WITHDRAWN', corrected_on: '2026-12-03T05:00:00Z', correction_report_id: null }] });
    openResults(results([r], { tests_reported: ['CBC', 'LFT'] }));
    const alt = await screen.findByTestId(`value-${V1}-ALT`);
    expect(alt).not.toHaveTextContent(/Withdrawn|Corrected/);
    expect(screen.getByText(/This PDF also prints Complete blood count, which was withdrawn on 3 Dec 2026/)).toBeInTheDocument();
  });

  test('the_fixture_guard_refuses_a_shape_the_api_never_sends', () => {
    expect(() => results([report({ corrected_later: [{ test: 'K', change: 'WITHDRAWN', corrected_on: null,
      correction_report_id: null }] })])).toThrow(/never sends/);
  });
});

describe('Z-10: server time', () => {
  test('reload_with_phone_31_min_fast_keeps_the_visit', async () => {
    // A phone 31 minutes fast; the tab was discarded and reloads with a stored session (offset from the server's Date
    // header, stored at sign-in) — 25 server-minutes left. No answer has arrived yet in this page load.
    const real = Date.now();
    vi.useFakeTimers({ now: real + 31 * 60_000, shouldAdvanceTime: true, toFake: ['Date'] });
    storePatientSession({ expiresAt: new Date(real + 25 * 60_000).toISOString(), offsetMs: -31 * 60_000 });
    fakeServer({
      // The order answer comes late and without a Date header: the page must not judge the end on the phone's clock.
      'GET /api/v1/patient/order': () => new Promise((ok) => { setTimeout(() => ok(json(200, patientOrder())), 80); }),
    });
    renderAt('/o');
    expect(await screen.findByText('Complete blood count')).toBeInTheDocument();
    await act(async () => { await new Promise((r) => setTimeout(r, 300)); });
    expect(screen.queryByRole('heading', { name: 'Your visit has ended' })).toBeNull();
    expect(screen.getByText('Complete blood count')).toBeInTheDocument();
  });

  test('results_as_of_uses_server_time_on_a_phone_31_minutes_fast', async () => {
    const real = Date.parse('2026-12-04T06:00:10Z');
    vi.useFakeTimers({ now: real + 31 * 60_000, shouldAdvanceTime: true, toFake: ['Date'] });
    const dated = (r: Response) => { r.headers.set('Date', new Date(real).toUTCString()); return r; };
    storePatientSession({ expiresAt: new Date(real + 25 * 60_000).toISOString(), offsetMs: -31 * 60_000 });
    fakeServer({
      'GET /api/v1/patient/order': () => dated(json(200, ORDER)),
      'GET /api/v1/patient/order/results': () => dated(json(200, results([report()]))),
      'GET /api/v1/patient/order/abha': () => dated(json(200, { can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
        decision: null, recorded_at: null, publish_status: null, message: 'No ABHA.', abha_mask: null,
        abha_address_mask: null, abha_verified: false } satisfies Schemas['AbhaOut'])),
    });
    renderAt('/o');
    const asOf = await screen.findByText(/Results as of/);
    expect(asOf).toHaveTextContent(formatIST(new Date(real).toISOString()));   // 4 Dec 2026, 11:30 IST
    expect(asOf).not.toHaveTextContent('12:01 IST');
  });
});

describe('Z-9: never a button the page does not have; what to do when no text comes', () => {
  test('live_order_page_never_names_a_button_it_does_not_have', async () => {
    storePatientSession();
    fakeServer({ 'GET /api/v1/patient/order': () => json(200, patientOrder()) });
    renderAt('/o');
    expect(await screen.findByText('Complete blood count')).toBeInTheDocument();
    const page = document.body.textContent ?? '';
    // kills: the API's get_new_link_text ('press "Text me a new link" on your order page') shown on this page.
    if (!screen.queryByRole('button', { name: 'Text me a new link' })) expect(page).not.toContain('Text me a new link');
    expect(screen.getByText(/If this link stops working later, open it anyway: that page lets you ask for a new link by text\. Or ask your clinic for a new link\./))
      .toBeInTheDocument();
  });

  test('new_link_sent_says_what_to_do_if_no_text_comes', async () => {
    const user = userEvent.setup();
    fakeServer({
      'POST /api/v1/patient-links/peek': () => refusal(404, 'LINK_NOT_FOUND', 'This link is not valid.'),
      'POST /api/v1/patient-links/renew': () => json(202, { status: 'ACCEPTED' } satisfies Schemas['Accepted']),
    });
    arriveWithLink(LINK);
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Text me a new link' }));
    expect(await screen.findByText(/If no text comes within 15 minutes, ask the clinic or app that sent the order for a new link\./))
      .toBeInTheDocument();
  });

  test('result_link_page_names_whom_to_ask_when_no_text_comes', async () => {
    const user = userEvent.setup();
    storePatientSession();
    fakeServer({
      'GET /api/v1/patient/order': () => json(200, { ...ORDER, ask_about_text: 'the family member who ordered this for you' } satisfies Schemas['PatientOrderOut']),
      'GET /api/v1/patient/order/results': () => refusal(403, 'RESULT_LINK_REQUIRED', 'Open your results link'),
      'POST /api/v1/patient-links/find': () => json(202, { status: 'ACCEPTED' } satisfies Schemas['Accepted']),
    });
    renderAt('/o');
    await user.type(await screen.findByLabelText(/Mobile number the order was made for/), '9812340401');
    await user.click(screen.getByRole('button', { name: 'Text me a new link' }));
    await waitFor(() => expect(screen.getByTestId('new-link-sent')).toHaveTextContent(
      'If no text comes within 15 minutes, ask the family member who ordered this for you for a new link.'));
  });
});

describe('Z-4: Enter never sends the patient\'s ABHA', () => {
  test('enter_in_the_abha_code_field_never_confirms', async () => {
    const user = userEvent.setup();
    const VERIFY = 'POST /api/v1/patient/order/abha/verify/confirm';
    const s = openResults(results([report()]), {
      'GET /api/v1/patient/order/abha': () => json(200, { can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
        decision: null, recorded_at: null, publish_status: null, message: 'No ABHA.', abha_mask: null,
        abha_address_mask: null, abha_verified: false } satisfies Schemas['AbhaOut']),
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, { attempt_id: 'a77e0000-0000-4000-8000-000000000001',
        expires_in_seconds: 600, sent_to: '******9012' } satisfies Schemas['VerifyStartOut']),
    });
    await user.type(await screen.findByRole('textbox', { name: /^ABHA number/ }), '91123456789012{Enter}');
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    // kills: Enter in the ABHA number asks ABDM for a code (a text to the ABHA's own mobile) without the button.
    expect(fetchCalls(s, 'POST /api/v1/patient/order/abha/verify/start')).toBe(0);
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    await user.type(await screen.findByLabelText(/Code from ABDM/), '654321{Enter}');
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(fetchCalls(s, VERIFY)).toBe(0);
  });
});
