import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { abhaView, clinicOrder, clinicServer, event, ORDER_ID, send } from '../../test/clinic';
import { CADMIN_M, STAFF_M } from '../../test/people';
import { renderAt } from '../../test/render';
import { json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const PATH = `/orders/${ORDER_ID}`;
const API = `/api/v1/orders/${ORDER_ID}`;

describe('clinic order page', () => {
  test('opening_order_does_not_read_results', async () => {
    const server = clinicServer({}, { order: clinicOrder({ status: 'REPORT_READY', open_flags: ['REPORT_CORRECTED'],
      attention: 'REPORT_CORRECTED', results: { tests_reported: ['CBC'], tests_pending: ['HBA1C'], report_count: 2,
        current_report_ids: ['r2'] } }) });
    renderAt(PATH);
    await screen.findByRole('heading', { name: /Meera Iyer/ });
    await screen.findByRole('button', { name: 'Show results — this records that you reviewed them' });
    // kills: a results read in the page's mount effect (it would clear the clinic's flags — E-7)
    expect(server.calls.filter((c) => c.path.includes('/results'))).toHaveLength(0);
  });

  test('every_open_flag_listed_not_only_the_first', async () => {
    clinicServer({}, { order: clinicOrder({ attention: 'CRITICAL_RESULT', critical_unacknowledged: true,
      open_flags: ['CRITICAL_RESULT', 'REPORT_CORRECTED', 'TEST_NOT_PERFORMED'] }) });
    renderAt(PATH);
    const flags = await screen.findByTestId('open-flags');
    const items = within(flags).getAllByRole('listitem').map((li) => li.textContent);
    expect(items).toEqual(['A critical result has not been acknowledged yet.',
      'The lab corrected a report — look at the new version.', 'The lab could not perform a test.']);
  });

  test('timer_failed_flag_text', async () => {
    clinicServer({}, { order: clinicOrder({ attention: 'TIMER_FAILED', open_flags: ['TIMER_FAILED'] }) });
    renderAt(PATH);
    expect(await screen.findByText("Our system could not process this order's reminders — support has been told."))
      .toBeInTheDocument();
  });

  test('urgency_words_and_icon_in_the_header', async () => {
    clinicServer({});
    renderAt(PATH);
    const header = await screen.findByTestId('order-header');
    const urgent = within(header).getByText('Urgent');
    expect(urgent.closest('.badge')?.querySelector('svg')).not.toBeNull();
    expect(within(header).getByText('ABCD-1234')).toBeInTheDocument();
    expect(within(header).getByText('41 years, female')).toBeInTheDocument();
    expect(within(header).getByText('Sent to the lab')).toBeInTheDocument();
  });

  test('timeline_events_in_seq_order_with_door_actor_type_and_ist', async () => {
    clinicServer({}, { order: clinicOrder({ events: [
      event(3, { kind: 'STATUS_CHANGED', from_status: 'SENT', to_status: 'DECLINED', reason: 'LAB_DECLINED', door: 'API',
        actor_type: 'API_KEY', at: '2026-12-03T06:00:00Z' }),
      event(1, { to_status: 'SENT', at: '2026-12-03T04:00:00Z' }),
      event(2, { kind: 'REMINDER_SENT', to_status: 'SENT', door: 'SYSTEM', actor_type: 'SYSTEM', at: '2026-12-03T05:00:00Z' }),
    ] }) });
    renderAt(PATH);
    const table = await screen.findByRole('table', { name: 'Events on this order, oldest first' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getAllByRole('cell')[0]!.textContent)).toEqual(['1', '2', '3']);
    expect(rows[2]).toHaveTextContent('3 Dec 2026, 11:30 IST');
    expect(rows[2]).toHaveTextContent('Sent to the lab → Declined by the lab');
    expect(rows[2]).toHaveTextContent('the lab declined');
    expect(rows[2]).toHaveTextContent('software with an API key');
    expect(rows[2]).toHaveTextContent('software (API)');
    expect(rows[1]).toHaveTextContent('Reminder sent');
    expect(rows[1]).toHaveTextContent('the network (automatic)');
  });

  test('each_send_shows_evidence_and_its_price_snapshot', async () => {
    clinicServer({}, { order: clinicOrder({ sends: [
      send({ seq_no: 1, ended_at: '2026-12-03T05:00:00Z', end_reason: 'DECLINED', decline_reason: 'NO_CAPACITY',
        decline_note: 'Machine down today' }),
      send({ seq_no: 2, lab: { id: 'l2', name: 'Second Lab' }, choice_mode: 'ASK_PATIENT', evidence: 'PATIENT_LINK_OTP',
        evidence_actor_type: 'PATIENT_LINK', total_price_paise: 75000, total_price_rupees: '750.00',
        prices: [{ code: 'CBC', price_paise: 25000, price_rupees: '250.00' }, { code: 'HBA1C', price_paise: 50000, price_rupees: '500.00' }] }),
    ] }) });
    renderAt(PATH);
    const first = await screen.findByTestId('send-1');
    expect(first).toHaveTextContent('the clinic recorded the patient\'s choice');
    expect(first).toHaveTextContent('The lab declined');
    expect(first).toHaveTextContent('The lab has no capacity now');
    expect(first).toHaveTextContent('Machine down today');
    expect(within(first).getByText('₹800.00')).toBeInTheDocument();
    const second = screen.getByTestId('send-2');
    expect(second).toHaveTextContent('Second Lab');
    expect(second).toHaveTextContent('the patient confirmed with a code on their link');
    expect(within(second).getByText('₹250.00')).toBeInTheDocument();
    expect(within(second).getByText('₹750.00')).toBeInTheDocument();
    expect(second).toHaveTextContent('still at this lab');
  });

  test('patient_shows_masks_only', async () => {
    clinicServer({});
    renderAt(PATH);
    const patient = await screen.findByTestId('order-patient');
    expect(patient).toHaveTextContent('98xxxxxx11');
    expect(patient).toHaveTextContent('xx-xxxx-xxxx-1234');
    expect(patient).toHaveTextContent('Only part of the mobile and ABHA numbers is shown here.');
  });

  test('seeing_is_not_acting', async () => {
    clinicServer({}, { order: clinicOrder({ doctor: { id: 'd2', full_name: 'Dr. Colleague' },
      viewer_actions: { may_cancel: false, may_resend: false, may_acknowledge: false, may_correct_abha: false } }) });
    renderAt(PATH);
    expect(await screen.findByText(/Only Dr. Colleague or the clinic's staff can change this order/)).toBeInTheDocument();
    // kills: showing the actions from the role alone (amendments-orders §9)
    expect(screen.queryByRole('button', { name: 'Cancel the order' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Text the patient a new link' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Add or correct the ABHA on this order' })).toBeNull();
  });

  test('cancel_only_before_sample_with_reason_and_confirm', async () => {
    const user = userEvent.setup();
    const server = clinicServer({ [`POST ${API}/cancel`]: () => json(200, clinicOrder({ status: 'CANCELLED' })) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Cancel the order' }));
    const dialog = screen.getByRole('dialog', { name: 'Cancel order ABCD-1234 for Meera Iyer?' });
    await user.selectOptions(within(dialog).getByRole('combobox', { name: /Why/ }), 'ORDERED_IN_ERROR');
    expect(server.called(`POST ${API}/cancel`)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, cancel the order' }));
    await waitFor(() => expect(server.called(`POST ${API}/cancel`)).toHaveLength(1));
    expect(server.called(`POST ${API}/cancel`)[0]!.body).toEqual({ reason: 'ORDERED_IN_ERROR' });
  });

  test('no_cancel_after_the_sample', async () => {
    clinicServer({}, { order: clinicOrder({ status: 'SAMPLE_COLLECTED' }) });
    renderAt(PATH);
    expect(await screen.findByText('An order can be cancelled only before the lab collects the sample.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel the order' })).toBeNull();
  });

  test('resend_link_offers_result_purpose_when_results_exist', async () => {
    const user = userEvent.setup();
    const server = clinicServer({ [`POST ${API}/resend-link`]: () => json(202, { sent: true } satisfies Schemas['LinkResent']) },
      { order: clinicOrder({ status: 'REPORT_READY', results: { tests_reported: ['CBC'], tests_pending: ['HBA1C'], report_count: 1,
        current_report_ids: ['r1'] } }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    const dialog = screen.getByRole('dialog');
    // web review r2 (API2-2): the only link the route would send — no choice offered
    expect(dialog).toHaveTextContent('The patient gets a link to see the results.');
    await user.click(within(dialog).getByRole('button', { name: 'Send the link' }));
    await waitFor(() => expect(server.called(`POST ${API}/resend-link`)).toHaveLength(1));
    expect(server.called(`POST ${API}/resend-link`)[0]!.body).toEqual({ purpose: 'RESULT' });
    expect(await screen.findByText('A new link was texted to the patient.')).toBeInTheDocument();
  });

  test('resend_without_results_sends_the_choice_purpose', async () => {
    const user = userEvent.setup();
    const server = clinicServer({ [`POST ${API}/resend-link`]: () => json(202, { sent: true } satisfies Schemas['LinkResent']) },
      { order: clinicOrder({ status: 'AWAITING_PATIENT_CHOICE', lab: null }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).queryByRole('radio')).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: 'Send the link' }));
    await waitFor(() => expect(server.called(`POST ${API}/resend-link`)).toHaveLength(1));
    // web review r2 (API2-2): the purpose is always named (the route's own default rule, resendStates.ts)
    expect(server.called(`POST ${API}/resend-link`)[0]!.body).toEqual({ purpose: 'CHOICE' });
  });

  test('resend_429_says_daily_limit', async () => {
    const user = userEvent.setup();
    clinicServer({ [`POST ${API}/resend-link`]: () => refusal(429, 'TOO_MANY_LINKS', 'Too many links') });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Send the link' }));
    expect(await within(screen.getByRole('dialog')).findByText(/daily limit of links for this order/)).toBeInTheDocument();
  });

  test('conflict_rereads_the_order', async () => {
    const user = userEvent.setup();
    let reads = 0;
    const server = clinicServer({
      [`GET ${API}`]: () => { reads += 1; return json(200, clinicOrder(reads > 1 ? { status: 'ACCEPTED' } : {})); },
      [`POST ${API}/cancel`]: () => refusal(409, 'ORDER_STATE_CONFLICT', 'state'),
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Cancel the order' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Yes, cancel the order' }));
    // web review r2 (UX2-5): said outside the dialog it closes, and kept through the re-read
    expect(await screen.findByText(/The order was NOT cancelled/)).toBeInTheDocument();
    await waitFor(() => expect(server.called(`GET ${API}`).length).toBeGreaterThanOrEqual(2));
    expect(await screen.findAllByText('Accepted by the lab')).not.toHaveLength(0);
  });

  test('not_found_says_not_found', async () => {
    clinicServer({ [`GET ${API}`]: () => refusal(404, 'ORDER_NOT_FOUND', 'No order') });
    renderAt(PATH);
    expect(await screen.findByText(/No order with this id is visible to you/)).toBeInTheDocument();
  });

  test('a_placed_order_is_confirmed_on_its_page', async () => {
    clinicServer({});
    const { router } = renderAt('/orders');
    await router.navigate(PATH, { state: { placed: 'ABCD-1234' } });
    expect(await screen.findByText(/Order ABCD-1234 was placed/)).toBeInTheDocument();
  });

  test('order_page_is_axe_clean', async () => {
    clinicServer({}, { order: clinicOrder({ open_flags: ['REPORT_CORRECTED'], sends: [send(), send({ seq_no: 2 })] }) });
    renderAt(PATH);
    await screen.findByTestId('open-flags');
    await screen.findByText('A SERVER MESSAGE about ABHA.');
    await expectNoAxeViolations(document.body);
  });
});

describe('the order ABHA panel', () => {
  test('abha_status_shows_binding_and_whether_the_patient_answered_never_the_answer', async () => {
    clinicServer({ [`GET ${API}/abha`]: () => json(200, abhaView({ abha_binding: 'CONFIRMED', patient_answered: true,
      decision: 'AGREED', publish_status: 'WAITING_FOR_ABDM' })) });
    renderAt(PATH);
    const panel = await screen.findByTestId('abha-panel');
    expect(await within(panel).findByText('Confirmed with ABDM (code from the ABHA\'s mobile)')).toBeInTheDocument();
    expect(within(panel).getByText('Yes, the patient has answered')).toBeInTheDocument();
    expect(within(panel).getByText('A SERVER MESSAGE about ABHA.')).toBeInTheDocument();
    // even if a server ever sent the decision, the clinic page never shows it
    expect(panel.textContent).not.toMatch(/AGREED|agreed|WAITING_FOR_ABDM/);
  });

  test('correct_abha_patch_uses_an_idempotency_key', async () => {
    const user = userEvent.setup();
    const server = clinicServer({ [`PATCH ${API}/abha`]: () => json(200, abhaView({ abha_mask: 'xx-xxxx-xxxx-9999' })) });
    renderAt(PATH);
    const form = await screen.findByRole('form', { name: 'Add or correct the ABHA on this order' });
    await user.type(within(form).getByLabelText(/ABHA number/), '12');
    await user.click(within(form).getByRole('button', { name: 'Save the ABHA' }));
    expect(within(form).getByText(/An ABHA number has 14 digits/)).toBeInTheDocument();
    expect(server.called(`PATCH ${API}/abha`)).toHaveLength(0);
    await user.clear(within(form).getByLabelText(/ABHA number/));
    await user.type(within(form).getByLabelText(/ABHA number/), '91-4455-6677-9999');
    await user.click(within(form).getByRole('button', { name: 'Save the ABHA' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Yes, save it' }));
    await waitFor(() => expect(server.called(`PATCH ${API}/abha`)).toHaveLength(1));
    const call = server.called(`PATCH ${API}/abha`)[0]!;
    expect(call.body).toEqual({ abha_number: '91-4455-6677-9999' });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('sender_verify_never_offers_agree', async () => {
    const user = userEvent.setup();
    const server = clinicServer({
      [`POST ${API}/abha/verify/start`]: () => json(200, { attempt_id: 'a0000000-0000-4000-8000-0000000000a7',
        expires_in_seconds: 300, sent_to: 'xxxxxxxx21' } satisfies Schemas['VerifyStartOut']),
      [`POST ${API}/abha/verify/confirm`]: () => json(200, { verified: true, abha_mask: 'xx-xxxx-xxxx-1234',
        abha_address_mask: 'me***@abdm', kyc_verified: true, abha: abhaView({ abha_binding: 'CONFIRMED' }),
        patient_asked: true } satisfies Schemas['VerifyOut']),
    });
    renderAt(PATH);
    const panel = await screen.findByTestId('abha-panel');
    await user.click(await within(panel).findByRole('button', { name: 'Ask ABDM for the code' }));
    await waitFor(() => expect(server.called(`POST ${API}/abha/verify/start`)).toHaveLength(1));
    expect(server.called(`POST ${API}/abha/verify/start`)[0]!.body).toEqual({ method: 'ABHA_NUMBER' });
    expect(await within(panel).findByText('ABDM sent a code to xxxxxxxx21.')).toBeInTheDocument();
    // no yes/no about adding results anywhere on the clinic's side
    expect(within(panel).queryByRole('radio')).toBeNull();
    expect(within(panel).queryByText(/add these results/i)).toBeNull();
    await user.type(within(panel).getByLabelText(/6-digit code from ABDM/), '123456');
    await user.click(within(panel).getByRole('checkbox', { name: /text the patient their results link/ }));
    await user.click(within(panel).getByRole('button', { name: 'Confirm the ABHA' }));
    await waitFor(() => expect(server.called(`POST ${API}/abha/verify/confirm`)).toHaveLength(1));
    const body = server.called(`POST ${API}/abha/verify/confirm`)[0]!.body as Record<string, unknown>;
    expect(body).toEqual({ attempt_id: 'a0000000-0000-4000-8000-0000000000a7', otp: '123456', ask_patient: true });
    expect('agree' in body).toBe(false);    // kills: a sender answering the ABHA question for the patient (S-2)
    expect(await within(panel).findByText('Confirmed with ABDM. The patient was texted their results link.')).toBeInTheDocument();
  });

  test('abha_person_mismatch_is_explained', async () => {
    const user = userEvent.setup();
    clinicServer({
      [`POST ${API}/abha/verify/start`]: () => json(200, { attempt_id: 'a0000000-0000-4000-8000-0000000000a7',
        expires_in_seconds: 300, sent_to: 'xxxxxxxx21' } satisfies Schemas['VerifyStartOut']),
      [`POST ${API}/abha/verify/confirm`]: () => refusal(409, 'ABHA_PERSON_MISMATCH', 'ABDM details … PATCH /api/v1/orders/…'),
    });
    renderAt(PATH);
    const panel = await screen.findByTestId('abha-panel');
    await user.click(await within(panel).findByRole('button', { name: 'Ask ABDM for the code' }));
    await user.type(await within(panel).findByLabelText(/6-digit code from ABDM/), '123456');
    await user.click(within(panel).getByRole('button', { name: 'Confirm the ABHA' }));
    expect(await within(panel).findByText(/cancel this order before the sample is taken and place a new one with the right details/))
      .toBeInTheDocument();
    expect(panel.textContent).not.toContain('PATCH /api');   // never an integrator's sentence
  });

  test('abdm_off_hides_verify', async () => {
    const user = userEvent.setup();
    clinicServer({ [`POST ${API}/abha/verify/start`]: () => refusal(409, 'ABDM_OFF', 'ABDM is switched off') });
    renderAt(PATH);
    const panel = await screen.findByTestId('abha-panel');
    await user.click(await within(panel).findByRole('button', { name: 'Ask ABDM for the code' }));
    expect(await within(panel).findByText(/Confirming an ABHA is not available right now/)).toBeInTheDocument();
    expect(within(panel).queryByRole('button', { name: 'Ask ABDM for the code' })).toBeNull();
  });

  test('a_confirmed_abha_is_not_offered_for_verification_and_staff_may_correct', async () => {
    clinicServer({ [`GET ${API}/abha`]: () => json(200, abhaView({ abha_binding: 'LINKED' })) }, { m: STAFF_M });
    renderAt(PATH);
    const panel = await screen.findByTestId('abha-panel');
    expect(await within(panel).findByText('Results linked to this ABHA')).toBeInTheDocument();
    expect(within(panel).queryByRole('button', { name: 'Ask ABDM for the code' })).toBeNull();
  });

  test('admin_sees_the_page_too', async () => {
    clinicServer({}, { m: CADMIN_M });
    renderAt(PATH);
    expect(await screen.findByTestId('order-header')).toBeInTheDocument();
  });
});
