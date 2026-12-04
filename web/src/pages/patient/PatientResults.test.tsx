import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { PATIENT_HEADER, PATIENT_TEST_NAMES, apiShaped, patientOrder, patientValue, storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { SENTINEL, sentinelValue } from '../../test/sentinels';
import { fakeServer, json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const ORDER = patientOrder({ status: 'REPORT_READY', results_available: true, can_choose_lab: false,
  can_decide_later: false, can_cancel: false, lab: { id: 'l1', name: 'City Lab', opening_hours: [],
    address: { line1: '5 Road', line2: null, city: 'Bengaluru', pincode: '560034' } } });

function report(over: Partial<Schemas['PatientReportOut']> = {}): Schemas['PatientReportOut'] {
  return { id: 'aaaaaaaa-0000-4000-8000-000000000001', version: 1, tests: ['CBC'], critical: false,
    created_at: '2026-12-03T08:35:00Z', values: [patientValue({ test_code: 'CBC', value_quantity: '13.1', unit: 'g/dL',
      reference_low: '12.0', reference_high: '15.0', flag: 'NORMAL' })], correction: null, corrected_later: [], ...over };
}

function results(over: Partial<Schemas['PatientResultsOut']> = {}): Schemas['PatientResultsOut'] {
  return apiShaped({ order_id: ORDER.id, status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'],
    tests_not_performed: [], complete: false, reports: [report()], critical_notice: null, patient: PATIENT_HEADER,
    test_names: PATIENT_TEST_NAMES, ...over });
}

const QUESTION = 'Add the results of this order to your ABHA record?';
function abha(over: Partial<Schemas['AbhaOut']> = {}): Schemas['AbhaOut'] {
  return { can_add: true, reason: null, question: QUESTION, decision: null, recorded_at: null, publish_status: null,
    message: 'You decide whether the results of this order are added to your ABHA record.', abha_mask: 'xx-xxxx-xxxx-1234',
    abha_address_mask: null, abha_verified: false, ...over };
}
const NO_ABHA = abha({ can_add: false, reason: 'NO_ABHA_NUMBER', question: null, abha_mask: null,
  message: 'No ABHA number or ABHA address was given with this order, so its results cannot be added to your ABHA record yet.' });

function open(r: unknown = results(), a: unknown = abha(), extra: Record<string, Handler> = {}, order = ORDER) {
  storePatientSession();
  const server = fakeServer({
    'GET /api/v1/patient/order': () => json(200, order),
    'GET /api/v1/patient/order/results': () => json(200, r),
    'GET /api/v1/patient/order/abha': () => json(200, a),
    ...extra,
  });
  return { server, ...renderAt('/o') };
}

describe('the patient results', () => {
  test('current_reports_only_with_the_correction_sentence', async () => {
    // The API sends a FIXED sentence per reason (backend/app/results/schemas.py:CORRECTION_TEXT), never a date (API-30).
    const text = 'A value was corrected.';
    open(results({ reports: [report({ version: 2, correction: { corrected_on: '2026-12-02T05:00:00Z', reason: 'VALUE_ERROR',
      text } })] }));
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByText(/Report version 2/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Complete blood count' })).toBeInTheDocument();
    expect(screen.getByText('13.1 g/dL')).toBeInTheDocument();
  });

  test('critical_notice_shown_verbatim', async () => {
    const notice = 'One of your results needs urgent attention. Please contact your doctor today.';
    open(results({ critical_notice: notice }));
    const alert = await screen.findByText(notice);
    expect(alert.closest('[role="alert"]')).not.toBeNull();
  });

  test('pending_tests_listed', async () => {
    open();
    expect(await screen.findByText('Still waiting for:')).toBeInTheDocument();
    expect(screen.getByText('Still waiting for:').parentElement).toHaveTextContent('Still waiting for: HbA1c');
  });

  test('tests_not_performed_listed_plainly', async () => {
    open(results({ tests_pending: [], tests_not_performed: ['HBA1C'] }));
    expect((await screen.findByText('The lab could not do:')).parentElement).toHaveTextContent('The lab could not do: HbA1c');
  });

  test('closed_not_performed_explained', async () => {
    open(results({ status: 'CLOSED_NOT_PERFORMED', reports: [], tests_reported: [], tests_pending: [],
      tests_not_performed: ['CBC', 'HBA1C'] }), abha(), {}, { ...ORDER, status: 'CLOSED_NOT_PERFORMED' });
    expect(await screen.findByText(/could not do any of the tests/)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Your ABHA health record' })).toBeNull();
  });

  test('all_withdrawn_shows_no_results_yet', async () => {
    open(results({ status: 'IN_TESTING', reports: [], tests_reported: [], tests_pending: ['CBC', 'HBA1C'] }), abha(), {},
      { ...ORDER, status: 'IN_TESTING', results_available: false });
    expect(await screen.findByText(/There are no results to show yet\./)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Get the report PDF' })).toBeNull();
  });

  test('no_free_text_reaches_the_patient', async () => {
    // Fields the patient's answer does not carry today; if a future API sent them, none may reach the screen.
    const leaky = { ...report({ values: [patientValue(sentinelValue({ test_code: 'CBC' }))] }), comment: SENTINEL,
      correction_note: SENTINEL, withdrawal_note: SENTINEL, conclusion: SENTINEL, interpreter: { name: SENTINEL } };
    open(results({ reports: [leaky as Schemas['PatientReportOut']] }));
    await screen.findByRole('heading', { name: 'Complete blood count' });
    expect(document.body.textContent).not.toContain(SENTINEL);
  });

  test('download_two_step', async () => {
    const user = userEvent.setup();
    const { server } = open(results(), abha(), { 'POST /api/v1/patient/order/results/aaaaaaaa-0000-4000-8000-000000000001/download-link':
      () => json(200, { url: `/api/v1/files/onf_${'x'.repeat(40)}`,
        expires_at: new Date(Date.now() + 5 * 60_000).toISOString() } satisfies Schemas['DownloadLink']) });
    const get = await screen.findByRole('button', { name: 'Get the report PDF' });
    expect(server.calls.filter((c) => c.path.endsWith('/download-link'))).toHaveLength(0);
    await user.click(get);
    const link = await screen.findByRole('link', { name: 'Open the PDF' });
    expect(link).toHaveAttribute('href', `/api/v1/files/onf_${'x'.repeat(40)}`);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByText('The PDF link works for 5 more minutes.')).toBeInTheDocument();
    expect(document.querySelector('iframe, embed, object')).toBeNull();
  });

  test('pdf_link_refuses_other_urls', async () => {
    const user = userEvent.setup();
    open(results(), abha(), { 'POST /api/v1/patient/order/results/aaaaaaaa-0000-4000-8000-000000000001/download-link':
      () => json(200, { url: 'https://evil.example/onf_abcdefghijklmnopqrstuvwxyz',
        expires_at: '2026-12-03T09:00:00Z' } satisfies Schemas['DownloadLink']) });
    await user.click(await screen.findByRole('button', { name: 'Get the report PDF' }));
    expect(await screen.findByText('The report link could not be used. Please try again.')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Open the PDF' })).toBeNull();
  });

  test('result_link_required_page', async () => {
    open(refusal(403, 'RESULT_LINK_REQUIRED', 'Open the results link we texted you to see your results'), abha(), {
      'GET /api/v1/patient/order/results': () => refusal(403, 'RESULT_LINK_REQUIRED', 'Open the results link we texted you'),
    });
    expect(await screen.findByRole('heading', { name: 'Open your results link' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Your results' })).toBeNull();
  });

  test('results_visit_ends_after_10_idle_minutes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open();
    await screen.findByText('13.1 g/dL');
    expect(screen.getByText(/closes after 10 minutes without use/)).toBeInTheDocument();
    await act(async () => { await vi.advanceTimersByTimeAsync(9 * 60_000); });
    act(() => { fireEvent.pointerDown(document.body); });
    await act(async () => { await vi.advanceTimersByTimeAsync(9 * 60_000); });
    expect(screen.getByText('13.1 g/dL')).toBeInTheDocument();   // 18 minutes open, never 10 idle
    await act(async () => { await vi.advanceTimersByTimeAsync(61_000 + 1000); });
    expect(screen.getByRole('heading', { name: 'Your visit has ended' })).toBeInTheDocument();
    expect(screen.queryByText('13.1 g/dL')).toBeNull();
    expect(sessionStorage.getItem('onp.session')).toBeNull();
  });

  test('results_page_is_axe_clean', async () => {
    const { container } = open();
    await screen.findByRole('heading', { name: 'Your ABHA health record' });
    await expectNoAxeViolations(container);
  });
});

describe('the ABHA question', () => {
  test('abha_choice_has_no_default_and_submit_waits_for_it', async () => {
    const user = userEvent.setup();
    const { server } = open();
    const form = await screen.findByTestId('abha-question');
    const radios = within(form).getAllByRole('radio');
    expect(radios).toHaveLength(2);
    for (const r of radios) expect(r).not.toBeChecked();
    expect(within(form).getByRole('group', { name: QUESTION })).toBeInTheDocument();
    const save = within(form).getByRole('button', { name: 'Save my answer' });
    expect(save).toBeDisabled();
    await user.click(save);
    expect(server.called('POST /api/v1/patient/order/abha')).toHaveLength(0);
    await user.click(within(form).getByRole('radio', { name: 'No, do not add them' }));
    expect(save).toBeEnabled();
  });

  test('answer_can_be_changed_latest_wins', async () => {
    const user = userEvent.setup();
    const answers: unknown[] = [];
    const { server } = open(results(), abha(), { 'POST /api/v1/patient/order/abha': (c) => {
      answers.push(c.body);
      const yes = (c.body as { agree: boolean }).agree;
      return json(200, abha({ decision: yes ? 'AGREED' : 'DECLINED', recorded_at: '2026-12-03T09:00:00Z',
        publish_status: yes ? 'WAITING_FOR_ABDM' : 'NOT_REQUESTED',
        message: yes ? 'Thank you. The results of this order will be added to your ABHA record when the connection is available. Nothing has been sent yet.'
          : 'The results of this order will not be added to your ABHA record.' }));
    } });
    await user.click(await screen.findByRole('radio', { name: 'Yes, add these results to my ABHA record' }));
    await user.click(screen.getByRole('button', { name: 'Save my answer' }));
    expect(await screen.findByText(/will be added to your ABHA record when the connection is available/)).toBeInTheDocument();
    expect(screen.getByText(/You said yes on 3 Dec 2026, 14:30 IST/)).toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: 'No, do not add them' }));
    await user.click(screen.getByRole('button', { name: 'Save my answer' }));
    expect(await screen.findByText('The results of this order will not be added to your ABHA record.')).toBeInTheDocument();
    expect(answers).toEqual([{ agree: true }, { agree: false }]);
    expect(server.called('POST /api/v1/patient/order/abha')[0]?.headers.get('X-Patient-Token')).toMatch(/^onps_/);
  });

  test('publish_status_message_rendered_from_the_api', async () => {
    const message = 'Your results were added to your ABHA record on 3 Dec 2026.';
    open(results(), abha({ decision: 'AGREED', publish_status: 'ADDED', recorded_at: '2026-12-03T09:00:00Z', message }));
    expect(await screen.findByTestId('abha-message')).toHaveTextContent(message);
  });

  test('waiting_for_your_answer_highlights_the_question', async () => {
    open(results(), abha({ publish_status: 'WAITING_FOR_YOUR_ANSWER' }));
    const form = await screen.findByTestId('abha-question');
    expect(form).toHaveClass('tone-warning');
    expect(within(form).getByText('We are waiting for your answer.')).toBeInTheDocument();
  });

  test('withdrawn_by_lab_message', async () => {
    const message = 'The lab withdrew a report that was added to your ABHA record; it was taken out again.';
    open(results(), abha({ decision: 'AGREED', publish_status: 'WITHDRAWN_BY_LAB', message }));
    expect(await screen.findByTestId('abha-message')).toHaveTextContent(message);
  });

  test('confirm_own_abha_offered_only_on_an_order_sent_without_one', async () => {
    open(results(), abha());
    await screen.findByTestId('abha-question');
    expect(screen.queryByRole('heading', { name: 'Confirm your own ABHA' })).toBeNull();
  });

  test('cannot_add_shows_the_apis_reason_and_offers_confirm', async () => {
    open(results(), NO_ABHA);
    expect(await screen.findByTestId('abha-message')).toHaveTextContent(NO_ABHA.message);
    expect(screen.getByRole('heading', { name: 'Confirm your own ABHA' })).toBeInTheDocument();
    expect(screen.queryByTestId('abha-question')).toBeNull();
  });

  async function startConfirm(user: ReturnType<typeof userEvent.setup>) {
    await user.type(await screen.findByRole('textbox', { name: /^ABHA number/ }), '91123456789012');
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    await user.type(await screen.findByLabelText(/Code from ABDM/), '654321');
  }
  const START: Schemas['VerifyStartOut'] = { attempt_id: 'a77e0000-0000-4000-8000-000000000001', expires_in_seconds: 600, sent_to: '******9012' };
  const VERIFIED: Schemas['VerifyOut'] = { verified: true, kyc_verified: true, abha_mask: 'xx-xxxx-xxxx-9012', abha_address_mask: 'xx@abdm',
    abha: abha({ abha_mask: 'xx-xxxx-xxxx-9012', abha_verified: true, abha_binding: 'CONFIRMED' }) };

  test('confirm_never_sends_agree_without_the_explicit_choice', async () => {
    const user = userEvent.setup();
    const { server } = open(results(), NO_ABHA, {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, START),
      'POST /api/v1/patient/order/abha/verify/confirm': () => json(200, VERIFIED),
    });
    await startConfirm(user);
    expect(server.called('POST /api/v1/patient/order/abha/verify/start')[0]?.body)
      .toEqual({ method: 'ABHA_NUMBER', abha_number: '91123456789012' });
    for (const r of screen.getAllByRole('radio', { name: /Yes, add|^No$/ })) expect(r).not.toBeChecked();
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    await screen.findByText('Your ABHA is confirmed for this order.');
    const body = server.called('POST /api/v1/patient/order/abha/verify/confirm')[0]?.body as Record<string, unknown>;
    expect(body).toEqual({ attempt_id: START.attempt_id, otp: '654321' });
    expect('agree' in body).toBe(false);
    // The order now carries the ABHA: the question is asked on its own.
    expect(await screen.findByTestId('abha-question')).toBeInTheDocument();
  });

  test('confirm_sends_the_answer_the_person_chose', async () => {
    const user = userEvent.setup();
    const { server } = open(results(), NO_ABHA, {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, START),
      'POST /api/v1/patient/order/abha/verify/confirm': () => json(200, VERIFIED),
    });
    await startConfirm(user);
    await user.click(screen.getByRole('radio', { name: 'No, do not add them' }));
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    await screen.findByText('Your ABHA is confirmed for this order.');
    expect(server.called('POST /api/v1/patient/order/abha/verify/confirm')[0]?.body)
      .toEqual({ attempt_id: START.attempt_id, otp: '654321', agree: false });
  });

  test('wrong_code_message_never_says_whether_an_abha_exists', async () => {
    const user = userEvent.setup();
    open(results(), NO_ABHA, {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, START),
      'POST /api/v1/patient/order/abha/verify/confirm': () => refusal(422, 'ABHA_OTP_WRONG', 'The code was not accepted; ask for a new code', 'otp'),
    });
    await startConfirm(user);
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The code did not work. Check it and try again, or ask for a new code.');
    expect(alert.textContent ?? '').not.toMatch(/exist|not found|no such|unknown|registered/i);
  });

  test('self_link_needs_kyc_and_needs_dob_messages', async () => {
    const user = userEvent.setup();
    let code = 'ABHA_SELF_LINK_NEEDS_KYC';
    open(results(), NO_ABHA, {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, START),
      'POST /api/v1/patient/order/abha/verify/confirm': () => refusal(409, code, 'send it with method ABHA_NUMBER'),
    });
    await startConfirm(user);
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/checked against an ID/);
    expect(screen.getByRole('alert').textContent).not.toContain('method ABHA_NUMBER');
    code = 'ABHA_SELF_LINK_NEEDS_DOB';
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/no date of birth/));
  });

  test('too_many_abha_codes_message', async () => {
    const user = userEvent.setup();
    open(results(), NO_ABHA, { 'POST /api/v1/patient/order/abha/verify/start': () => refusal(429, 'TOO_MANY_ABHA_CODES', 'tomorrow') });
    await user.type(await screen.findByRole('textbox', { name: /^ABHA number/ }), '91123456789012');
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Too many ABHA codes were asked for this order.');
  });

  test('abha_service_unavailable_says_try_later', async () => {
    const user = userEvent.setup();
    open(results(), NO_ABHA, { 'POST /api/v1/patient/order/abha/verify/start': () => refusal(503, 'ABHA_SERVICE_UNAVAILABLE', 'x') });
    await user.type(await screen.findByRole('textbox', { name: /^ABHA number/ }), '91123456789012');
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The ABHA service is not answering right now. Please try again later.');
  });

  test('abdm_off_hides_confirm', async () => {
    const user = userEvent.setup();
    open(results(), NO_ABHA, { 'POST /api/v1/patient/order/abha/verify/start': () => refusal(409, 'ABDM_OFF',
      'ABHA verification is not available: ABDM is switched off') });
    await user.type(await screen.findByRole('textbox', { name: /^ABHA number/ }), '91123456789012');
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    expect(await screen.findByText('Confirming an ABHA is not available right now.')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Confirm your own ABHA' })).toBeNull();
    expect(screen.queryByRole('textbox', { name: /^ABHA number/ })).toBeNull();
  });

  test('abha_is_axe_clean_with_the_confirm_step', async () => {
    const user = userEvent.setup();
    const { container } = open(results(), NO_ABHA, { 'POST /api/v1/patient/order/abha/verify/start': () => json(200, START) });
    await user.type(await screen.findByRole('textbox', { name: /^ABHA number/ }), '91123456789012');
    await expectNoAxeViolations(container);
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    await screen.findByLabelText(/Code from ABDM/);
    await expectNoAxeViolations(container);
  });
});
