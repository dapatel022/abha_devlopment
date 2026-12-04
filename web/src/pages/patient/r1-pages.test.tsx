/** Web review round 1 — the patient's order, lab list, results and ABHA pages (Y-5, Y-6, Y-8, Y-10, Y-14, UX, API). */
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { resetServerClock } from '../../api/client';
import type { Schemas } from '../../api/types';
import { PATIENT_HEADER, PATIENT_TEST_NAMES, apiShaped, patientLab, patientOrder, patientValue, storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); vi.restoreAllMocks(); resetServerClock(); });

const RESULTS_ORDER = patientOrder({ status: 'COMPLETED', results_available: true, can_choose_lab: false,
  can_decide_later: false, can_cancel: false, lab: { id: 'l1', name: 'City Lab', opening_hours: [],
    address: { line1: '5 Road', line2: null, city: 'Bengaluru', pincode: '560034' } } });
const A = 'aaaaaaaa-0000-4000-8000-000000000001';
const B = 'bbbbbbbb-0000-4000-8000-000000000002';

function report(over: Partial<Schemas['PatientReportOut']> = {}): Schemas['PatientReportOut'] {
  return { id: A, version: 1, tests: ['CBC'], critical: false, created_at: '2026-12-02T08:35:00Z',
    values: [patientValue({ test_code: 'CBC', value_quantity: '6.9', unit: 'mmol/L', reference_low: '3.5', reference_high: '5.0',
      flag: 'CRITICAL_HIGH' })], correction: null, corrected_later: [], ...over };
}

function results(reports: Schemas['PatientReportOut'][], over: Partial<Schemas['PatientResultsOut']> = {}) {
  return apiShaped({ order_id: RESULTS_ORDER.id, status: 'COMPLETED', tests_reported: ['CBC'], tests_pending: [],
    tests_not_performed: [], complete: true, reports, critical_notice: null, patient: PATIENT_HEADER,
    test_names: PATIENT_TEST_NAMES, ...over } satisfies Schemas['PatientResultsOut']);
}

function abha(over: Partial<Schemas['AbhaOut']> = {}): Schemas['AbhaOut'] {
  return { can_add: true, reason: null, question: 'Add the results of this order to your ABHA record?', decision: null,
    recorded_at: null, publish_status: null, message: 'You decide.', abha_mask: 'xx-xxxx-xxxx-1234',
    abha_address_mask: null, abha_verified: false, ...over };
}

function openResults(r: Schemas['PatientResultsOut'], a: Schemas['AbhaOut'] = abha(), extra: Record<string, Handler> = {}, order = RESULTS_ORDER) {
  storePatientSession();
  const server = fakeServer({
    'GET /api/v1/patient/order': () => json(200, order),
    'GET /api/v1/patient/order/results': () => json(200, r),
    'GET /api/v1/patient/order/abha': () => json(200, a),
    ...extra,
  });
  return { server, ...renderAt('/o') };
}

describe('result values carry their own marks (Y-6)', () => {
  // Web review r2 (Z-2): fixtures in the API's shape — a mark names the ORDERED test (CBC) and the values carry their own
  // codes (HB); a report never carries a value for a code it marks (apiShaped). These reports cover the ONE panel, so
  // its parts take its mark.
  test('corrected_value_marked_on_the_value_itself_with_the_newer_value', async () => {
    const older = report({ values: [patientValue({ test_code: 'HB', value_quantity: '6.9', unit: 'mmol/L', flag: 'CRITICAL_HIGH' })],
      corrected_later: [{ test: 'CBC', change: 'CORRECTED', corrected_on: '2026-12-03T05:00:00Z', correction_report_id: B }] });
    const newer = report({ id: B, version: 2, created_at: '2026-12-03T05:00:00Z',
      values: [patientValue({ test_code: 'HB', value_quantity: '4.1', unit: 'mmol/L', flag: 'NORMAL' })],
      correction: { corrected_on: '2026-12-03T05:00:00Z', reason: 'VALUE_ERROR', text: 'A value was corrected.' } });
    openResults(results([older, newer]));
    const old = await screen.findByTestId(`value-${A}-HB`);
    expect(old).toHaveTextContent('Corrected — see the newer value');
    expect(old).toHaveTextContent('4.1 mmol/L');
    expect(old).toHaveClass('value-superseded');
    // The newer value itself has no such mark.
    expect(screen.getByTestId(`value-${B}-HB`)).not.toHaveTextContent('Corrected — see the newer value');
    // kills: one fixed sentence for the whole report (the old "a value repeated here was corrected").
    expect(screen.queryByText(/A value repeated here was corrected/)).toBeNull();
  });

  test('withdrawn_value_says_ignore_it_not_corrected', async () => {
    const r = report({ values: [patientValue({ test_code: 'HB', value_quantity: '6.9', unit: 'mmol/L', flag: 'CRITICAL_HIGH' })],
      corrected_later: [{ test: 'CBC', change: 'WITHDRAWN', corrected_on: null, correction_report_id: null }] });
    openResults(results([r]));
    const v = await screen.findByTestId(`value-${A}-HB`);
    expect(v).toHaveTextContent('Withdrawn — ignore this value');
    expect(v).not.toHaveTextContent(/Corrected|later report|newer/);
  });

  test.each([
    ['CRITICAL_HIGH', 'tone-critical'], ['CRITICAL_LOW', 'tone-critical'], ['CRITICAL', 'tone-critical'],
    ['HIGH', 'tone-warning'], ['LOW', 'tone-warning'], ['ABNORMAL', 'tone-warning'], ['NORMAL', 'tone-ok'],
  ] as const)('patient_flag_has_icon_tone_and_words %s', async (flag, tone) => {
    openResults(results([report({ values: [patientValue({ test_code: 'CBC', flag })] })]));
    const v = await screen.findByTestId(`value-${A}-CBC`);
    const badge = v.querySelector('.result-flag');
    expect(badge).not.toBeNull();
    expect(badge).toHaveClass(tone);
    expect(badge!.querySelector('svg')).not.toBeNull();
    expect(badge!.textContent!.trim().length).toBeGreaterThan(3);
  });

  // Web review r2 (Z-1, UX2-1) supersedes Y-6's "Within the lab's range": no flag = no range status, with or without a range.
  test('patient_unflagged_value_says_the_lab_did_not_mark_it_with_or_without_a_range', async () => {
    openResults(results([report({ tests: ['CBC', 'HBA1C'], values: [patientValue({ test_code: 'CBC', flag: null }),
      patientValue({ test_code: 'HBA1C', flag: null, reference_low: null, reference_high: null, reference_text: null })] })]));
    for (const code of ['CBC', 'HBA1C']) {
      const v = await screen.findByTestId(`value-${A}-${code}`);
      expect(v).toHaveTextContent('The lab did not mark this value — ask your doctor what it means.');
      expect(v).not.toHaveTextContent(/within/i);
    }
  });

  test('only_report_withdrawn_echoes_the_text_message', async () => {
    openResults(results([], { tests_reported: [], complete: false, tests_pending: ['CBC'], status: 'IN_TESTING' }), abha(),
      {}, { ...RESULTS_ORDER, status: 'IN_TESTING' });
    expect(await screen.findByText(/If you were told a report was withdrawn/)).toBeInTheDocument();
  });
});

describe('results first, and the PDF link on server time', () => {
  test('results_come_before_the_order_details_when_there_are_results', async () => {
    openResults(results([report()], { critical_notice: 'One of your results needs urgent attention.' }));
    const notice = await screen.findByText('One of your results needs urgent attention.');
    const tests = screen.getByText('Tests', { selector: 'dt' });
    // kills: results rendered after status, tests, lab and prices (the critical notice several screens down).
    expect(notice.compareDocumentPosition(tests) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test('pdf_link_survives_a_phone_clock_31_minutes_fast', async () => {
    const user = userEvent.setup();
    const real = Date.now();
    vi.useFakeTimers({ now: real + 31 * 60_000, shouldAdvanceTime: true, toFake: ['Date'] });
    const dated = (r: Response) => { r.headers.set('Date', new Date(real).toUTCString()); return r; };
    openResults(results([report()]), abha(), {
      [`POST /api/v1/patient/order/results/${A}/download-link`]: () => dated(json(200, {
        url: `/api/v1/files/onf_${'F'.repeat(30)}`, expires_at: new Date(real + 5 * 60_000).toISOString() } satisfies Schemas['DownloadLink'])),
    });
    await user.click(await screen.findByRole('button', { name: 'Get the report PDF' }));
    expect(await screen.findByRole('link', { name: 'Open the PDF' })).toBeInTheDocument();
    await act(async () => { await new Promise((r) => setTimeout(r, 1300)); });
    // kills: the expiry judged on the phone's clock (31 min fast: the link would vanish within a second).
    expect(screen.getByRole('link', { name: 'Open the PDF' })).toBeInTheDocument();
  });

  test('pdf_link_leaves_the_page_when_it_expires', async () => {
    const user = userEvent.setup();
    openResults(results([report()]), abha(), {
      [`POST /api/v1/patient/order/results/${A}/download-link`]: () => json(200, {
        url: `/api/v1/files/onf_${'F'.repeat(30)}`, expires_at: new Date(Date.now() + 1500).toISOString() } satisfies Schemas['DownloadLink']),
    });
    await user.click(await screen.findByRole('button', { name: 'Get the report PDF' }));
    expect(await screen.findByRole('link', { name: 'Open the PDF' })).toBeInTheDocument();
    // API-30: kills "the PDF link never expires".
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Open the PDF' })).toBeNull(), { timeout: 4000 });
    expect(screen.getByText('The PDF link has expired. Ask for it again.')).toBeInTheDocument();
  });

  test('no_results_link_notice_when_no_results_are_available', async () => {
    // API-30: kills "Open your results link" shown when results_available is false.
    storePatientSession();
    fakeServer({
      'GET /api/v1/patient/order': () => json(200, { ...RESULTS_ORDER, status: 'IN_TESTING',
        results_available: false } satisfies Schemas['PatientOrderOut']),
      'GET /api/v1/patient/order/results': () => refusal(403, 'RESULT_LINK_REQUIRED', 'x'),
    });
    renderAt('/o');
    await screen.findByText('Complete blood count');
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(screen.queryByRole('heading', { name: 'Open your results link' })).toBeNull();
  });
});

describe('the ABHA question explains itself (Y-10)', () => {
  test('abha_question_explains_what_yes_means', async () => {
    openResults(results([report()]));
    const form = await screen.findByTestId('abha-question');
    expect(form).toHaveTextContent(/ABHA is your/);
    expect(form).toHaveTextContent(/doctors you allow/);
    expect(within(form).getByLabelText('No, do not add them')).toBeInTheDocument();
    expect(screen.queryByText(/You can change your answer at any time/)).toBeNull();
  });

  test.each(['ADDING', 'ADDED'] as const)('after_%s_no_warns_it_cannot_remove_before_the_answer', async (status) => {
    openResults(results([report()]), abha({ publish_status: status, decision: 'AGREED', recorded_at: '2026-12-03T05:00:00Z' }));
    const form = await screen.findByTestId('abha-question');
    const warn = within(form).getByText(/already added stay in your ABHA record/);
    const no = within(form).getByLabelText('No, do not add them');
    // Said BEFORE the choice.
    expect(warn.compareDocumentPosition(no) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test('confirm_own_abha_answer_can_be_left_for_later', async () => {
    // UX-35: the optional answer in the confirm step can be cleared again.
    const user = userEvent.setup();
    const server = openResults(results([report()]), abha({ can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
      abha_mask: null }), {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, { attempt_id: 'at1', sent_to: '98xxxxxx01',
        expires_in_seconds: 300 } satisfies Schemas['VerifyStartOut']),
      'POST /api/v1/patient/order/abha/verify/confirm': () => json(200, { abha: abha(), verified: true, kyc_verified: true,
        abha_mask: 'xx-xxxx-xxxx-1234', abha_address_mask: 'xx@abdm' } satisfies Schemas['VerifyOut']),
    }).server;
    await user.type(await screen.findByLabelText(/ABHA number/, { selector: 'input:not([type=radio])' }), '12345678901234');
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    await user.click(await screen.findByLabelText('Yes, add these results to my ABHA record'));
    await user.click(screen.getByLabelText('Answer later'));
    await user.type(screen.getByLabelText(/Code from ABDM/), '123456');
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    await waitFor(() => expect(server.called('POST /api/v1/patient/order/abha/verify/confirm')).toHaveLength(1));
    expect(server.called('POST /api/v1/patient/order/abha/verify/confirm')[0]!.body).toEqual({ attempt_id: 'at1',
      otp: '123456' });
  });

  test('abha_code_must_be_six_digits_and_the_address_at_most_64', async () => {
    // API-27: the server wants 6 digits and an address of at most 64 characters.
    const user = userEvent.setup();
    const server = openResults(results([report()]), abha({ can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
      abha_mask: null }), {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, { attempt_id: 'at1', sent_to: '98xxxxxx01',
        expires_in_seconds: 300 } satisfies Schemas['VerifyStartOut']),
    }).server;
    await user.click(await screen.findByLabelText(/My ABHA address/));
    expect(screen.getByLabelText(/ABHA address/, { selector: 'input:not([type=radio])' })).toHaveAttribute('maxLength', '64');
    await user.click(screen.getByLabelText(/My 14-digit ABHA number/));
    await user.type(screen.getByLabelText(/ABHA number/, { selector: 'input:not([type=radio])' }), '12345678901234');
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    await user.type(await screen.findByLabelText(/Code from ABDM/), '12ab');
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    expect(await screen.findByText('Enter the 6 digits of the code.')).toBeInTheDocument();
    expect(server.called('POST /api/v1/patient/order/abha/verify/confirm')).toHaveLength(0);
  });
});

describe('choosing a lab (Y-8, Y-14, UX-4, UX-18, UX-36, API-26, API-28)', () => {
  function openChoice(extra: Record<string, Handler> = {}, order = patientOrder()) {
    storePatientSession();
    const server = fakeServer({
      'GET /api/v1/patient/order': () => json(200, order),
      'GET /api/v1/patient/order/labs': (c) => {
        const offset = Number(new URL(c.url, 'http://x').searchParams.get('offset') ?? 0);
        return json(200, { items: [patientLab('a1', 'Alpha Labs', 1.2, 60000), patientLab('b2', 'Beta Labs', 2.5, 50000)],
          total: 45, limit: 20, offset, sort: 'distance', location_approximate: false, name_search_within_radius: false,
          radius_km: 10 } satisfies Schemas['PatientLabList']);
      },
      ...extra,
    });
    renderAt('/o');
    return server;
  }

  test('lab_row_facts_are_separated', async () => {
    const user = userEvent.setup();
    openChoice();
    await user.type(await screen.findByLabelText(/Your pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    const row = (await screen.findAllByRole('listitem')).find((li) => li.textContent?.includes('Alpha Labs'))!;
    expect(row.textContent).toContain('1.2 km · Total at this lab: ₹600.00');
    expect(screen.getByText('Distances are measured from this pincode.')).toBeInTheDocument();
  });

  test('choosing_a_lab_confirms_in_place_and_collapses_the_list', async () => {
    const user = userEvent.setup();
    const chosen = patientOrder({ status: 'SENT', can_choose_lab: true, can_decide_later: false,
      lab: { id: 'a1', name: 'Alpha Labs', opening_hours: [], address: { line1: '5 Road', line2: null, city: 'Bengaluru',
        pincode: '560034' } }, prices: [{ code: 'CBC', price_paise: 30000, price_rupees: '300.00' }, { code: 'HBA1C', price_paise: 30000, price_rupees: '300.00' }],
      total_price_rupees: '600.00' });
    openChoice({ 'POST /api/v1/patient/order/choose': () => json(200, chosen) });
    await user.type(await screen.findByLabelText(/Your pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    await user.click(await screen.findByRole('button', { name: 'Choose Alpha Labs' }));
    await user.click(screen.getByRole('button', { name: 'Yes, send it' }));
    const said = await screen.findByText(/Your test will be done at Alpha Labs/);
    expect(said.closest('[role="status"]')).toHaveFocus();
    expect(screen.queryByRole('button', { name: /^Choose Beta Labs/ })).toBeNull();
    // A different lab needs an explicit press that warns first.
    await user.click(screen.getByRole('button', { name: 'Choose another lab' }));
    expect(screen.getByRole('dialog')).toHaveTextContent(/Alpha Labs/);
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, choose another lab' }));
    expect(await screen.findByLabelText(/Your pincode/)).toBeInTheDocument();
    // API-30: the chosen lab's total is the real one, never ₹0.00.
    expect(screen.getByText('₹600.00')).toBeInTheDocument();
  });

  test('refused_choice_shows_the_reason_inside_the_dialog_and_reads_the_order_again', async () => {
    const user = userEvent.setup();
    const server = openChoice({ 'POST /api/v1/patient/order/choose': () => refusal(409, 'ORDER_STATE_CONFLICT',
      'An order that is SAMPLE_COLLECTED cannot be changed') });
    await user.type(await screen.findByLabelText(/Your pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    await user.click(await screen.findByRole('button', { name: 'Choose Alpha Labs' }));
    await user.click(screen.getByRole('button', { name: 'Yes, send it' }));
    const dialog = screen.getByRole('dialog');
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent(/changed since you opened it/);
    expect(alert).not.toHaveTextContent(/SAMPLE_COLLECTED/);
    await waitFor(() => expect(server.called('GET /api/v1/patient/order')).toHaveLength(2));
  });

  test('location_is_sent_rounded_to_about_one_km', async () => {
    const user = userEvent.setup();
    const server = openChoice();
    vi.stubGlobal('navigator', { ...navigator, geolocation: { getCurrentPosition: (ok: PositionCallback) =>
      ok({ coords: { latitude: 12.935217, longitude: 77.624519 } } as GeolocationPosition) } });
    await user.click(await screen.findByRole('button', { name: /Use my location/ }));
    await waitFor(() => expect(server.called('GET /api/v1/patient/order/labs')).toHaveLength(1));
    const url = server.called('GET /api/v1/patient/order/labs')[0]!.url;
    // kills: toFixed(5) (the home to about a metre in every proxy log).
    expect(url).toContain('lat=12.94');
    expect(url).toContain('lon=77.62');
    expect(url).not.toContain('12.9352');
    expect(screen.getByText(/never your exact position/)).toBeInTheDocument();
  });

  test('more_labs_moves_focus_to_the_new_page_and_previous_goes_back_one_page', async () => {
    const user = userEvent.setup();
    const server = openChoice();
    await user.type(await screen.findByLabelText(/Your pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    await user.click(await screen.findByRole('button', { name: 'More labs' }));
    await waitFor(() => expect(screen.getByText('Labs 21–22 of 45')).toHaveFocus());
    await user.click(screen.getByRole('button', { name: 'More labs' }));
    await screen.findByText('Labs 41–42 of 45');
    await user.click(screen.getByRole('button', { name: 'Previous labs' }));
    // API-30: kills "Previous labs jumps back to page 1".
    expect(await screen.findByText('Labs 21–22 of 45')).toBeInTheDocument();
    const offsets = server.called('GET /api/v1/patient/order/labs').map((c) => new URL(c.url, 'http://x').searchParams.get('offset'));
    expect(offsets).toEqual(['0', '20', '40', '20']);
    // UX-36: the list's navigation has its own name (not a second "Choose a lab").
    expect(screen.getAllByRole('navigation').map((n) => n.getAttribute('aria-label'))).not.toContain('Choose a lab');
  });

  test('empty_list_offers_only_what_the_page_has', async () => {
    const user = userEvent.setup();
    openChoice({ 'GET /api/v1/patient/order/labs': () => json(200, { items: [], total: 0, limit: 20, offset: 0,
      sort: 'distance', location_approximate: false, name_search_within_radius: false, radius_km: 10 } satisfies Schemas['PatientLabList']) },
    patientOrder({ can_decide_later: false }));
    await user.type(await screen.findByLabelText(/Your pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    const empty = await screen.findByText(/No lab near/);
    // API-28: no "larger area" control exists; "decide at the lab" only when it is offered.
    expect(empty.textContent).not.toMatch(/larger area|decide at the lab/i);
  });
});

describe('the order (API-25, API-26, UX-23, UX-3)', () => {
  test('decide_later_reads_the_order_again', async () => {
    const user = userEvent.setup();
    const suggested = patientOrder({ can_confirm_suggestion: true, suggestion: { text: 'Your doctor suggests this lab.',
      lab: { id: 'l9', name: 'Suggested Lab', opening_hours: [], address: { line1: '1 Rd', line2: null, city: 'X', pincode: '560001' } } } });
    let reads = 0;
    storePatientSession();
    fakeServer({
      'GET /api/v1/patient/order': () => { reads += 1; return json(200, reads === 1 ? suggested
        : patientOrder({ code_active: true, suggestion: null })); },
      'POST /api/v1/patient/order/decide-later': () => json(200, { order_code: 'ABCD-EFGH-12',
        status: 'AWAITING_PATIENT_CHOICE' } satisfies Schemas['CodeOut']),
    });
    renderAt('/o');
    await screen.findByRole('button', { name: 'Yes, use this lab' });
    await user.click(screen.getByRole('button', { name: 'Decide at the lab instead' }));
    // kills: patching the order locally (the stale suggestion and its button stay — the API now answers 409).
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Yes, use this lab' })).toBeNull());
    expect(screen.getByText(/write it down or take a screenshot/i)).toBeInTheDocument();
    expect(screen.getByText(/A new code stops the old one/)).toBeInTheDocument();
  });

  test('refused_cancel_explains_in_our_words_inside_the_dialog', async () => {
    const user = userEvent.setup();
    storePatientSession();
    const server = fakeServer({
      'GET /api/v1/patient/order': () => json(200, patientOrder()),
      'POST /api/v1/patient/order/cancel': () => refusal(409, 'ORDER_STATE_CONFLICT',
        'An order that is SAMPLE_COLLECTED cannot be cancelled'),
    });
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Cancel this order' }));
    await user.click(screen.getByRole('button', { name: 'Yes, cancel the order' }));
    const alert = await within(screen.getByRole('dialog')).findByRole('alert');
    expect(alert).not.toHaveTextContent('SAMPLE_COLLECTED');
    expect(alert).toHaveTextContent(/changed since you opened it/);
    await waitFor(() => expect(server.called('GET /api/v1/patient/order')).toHaveLength(2));
  });
});
