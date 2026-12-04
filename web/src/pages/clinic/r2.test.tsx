/**
 * Web review round 2 — the clinic's pages (rulings Z-3, Z-4, Z-6, Z-8, Z-9, Z-15, Z-16; UX2-5, UX2-8, UX2-18,
 * UX2-20, API2-2, API2-8 mutants MA/MB/MC/ME, API2-9). Re-reads answer LATE (a real delay, DONT-DO #132).
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { abhaView, clinicAlert, clinicOrder, clinicReport, clinicResults, clinicServer, clinicValue, ORDER_ID, R1, R2 } from '../../test/clinic';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const PATH = `/orders/${ORDER_ID}`;
const API = `/api/v1/orders/${ORDER_ID}`;
const DELAY = 60;

function late(r: () => Response, ms = DELAY): Promise<Response> {
  return new Promise((ok) => { setTimeout(() => ok(r()), ms); });
}

/** The order is read again LATE after the first read. */
function lateOrder(orders: () => Schemas['OrderOut']): Handler {
  let reads = 0;
  return () => { reads += 1; return reads === 1 ? json(200, orders()) : late(() => json(200, orders())); };
}

function visible() {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
  document.dispatchEvent(new Event('visibilitychange'));
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('Z-8 / Z-16: the changed banner', () => {
  test('critical_change_alone_shows_the_changed_banner', async () => {
    // Kills mutant MA (the banner ignoring critical_unacknowledged): same event_seq, the critical state changed.
    let critical = false;
    const server = clinicServer({}, { order: clinicOrder({ event_seq: 7, critical_unacknowledged: false }),
      seq: () => ({ event_seq: 7, critical_unacknowledged: critical }) });
    renderAt(PATH);
    await waitFor(() => expect(server.called(`GET ${API}/seq`).length).toBeGreaterThanOrEqual(1));
    expect(screen.queryByText(/This order changed since/)).toBeNull();
    critical = true;
    visible();
    expect(await screen.findByText(/^This order changed since \d{2}:\d{2} IST\.$/)).toBeInTheDocument();
  });

  test('a_persons_own_action_leaves_no_changed_banner_after_the_reread', async () => {
    // With the order kept on screen during its re-read (Z-3), the change poll restarts with the newly read order.
    const user = userEvent.setup();
    let status: Schemas['OrderStatus'] = 'SENT';
    let seq = 2;
    const server = clinicServer({
      [`GET ${API}`]: lateOrder(() => clinicOrder({ status, event_seq: seq })),
      [`POST ${API}/cancel`]: () => { status = 'CANCELLED'; seq = 3; return json(200, clinicOrder({ status })); },
    }, { seq: () => ({ event_seq: seq, critical_unacknowledged: false }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Cancel the order' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, cancel the order' }));
    await waitFor(() => expect(server.called(`GET ${API}`).length).toBe(2));
    expect(await screen.findAllByText('Cancelled')).not.toHaveLength(0);
    await new Promise((r) => { setTimeout(r, 50); });
    expect(screen.queryByText(/This order changed since/)).toBeNull();
  });
});

describe('Z-9 / API2-2: offer only what the API will do', () => {
  test.each(['ACCEPTED', 'SAMPLE_COLLECTED'] as const)('resend_not_offered_while_the_lab_has_the_sample: %s', async (status) => {
    clinicServer({}, { order: clinicOrder({ status }) });
    renderAt(PATH);
    await screen.findByRole('heading', { name: 'What you can do' });
    expect(screen.queryByRole('button', { name: 'Text the patient a new link' })).toBeNull();
    expect(screen.getByText(/While the lab has the sample there is no link to send/)).toBeInTheDocument();
  });

  test('in_testing_with_reports_offers_a_results_link', async () => {
    const user = userEvent.setup();
    const server = clinicServer({ [`POST ${API}/resend-link`]: () => json(202, { sent: true } satisfies Schemas['LinkResent']) },
      { order: clinicOrder({ status: 'IN_TESTING', results: { tests_reported: ['CBC'], tests_pending: ['HBA1C'],
        report_count: 1, current_report_ids: [R1] } }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Send the link' }));
    await waitFor(() => expect(server.called(`POST ${API}/resend-link`)).toHaveLength(1));
    expect(server.called(`POST ${API}/resend-link`)[0]!.body).toEqual({ purpose: 'RESULT' });
  });

  test('no_choice_radio_on_a_results_order', async () => {
    const user = userEvent.setup();
    clinicServer({}, { order: clinicOrder({ status: 'REPORT_READY', results: { tests_reported: ['CBC'], tests_pending: ['HBA1C'],
      report_count: 1, current_report_ids: [R1] } }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).queryByRole('radio')).toBeNull();
    expect(dialog).toHaveTextContent(/link to see the results/);
  });

  test('a_409_on_an_unchanged_order_shows_the_apis_reason', async () => {
    const user = userEvent.setup();
    const server = clinicServer({
      [`GET ${API}`]: lateOrder(() => clinicOrder({ status: 'SENT' })),
      [`POST ${API}/resend-link`]: () => refusal(409, 'SENDER_NOT_SENDABLE', 'Your clinic is paused: no new links can be sent.'),
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Send the link' }));
    expect(await within(dialog).findByText('Your clinic is paused: no new links can be sent.')).toBeInTheDocument();
    expect(screen.queryByText(/This order changed since you opened it/)).toBeNull();
    expect(server.called(`POST ${API}/resend-link`)).toHaveLength(1);
  });

  test('a_resend_state_conflict_shows_the_apis_words_and_rereads', async () => {
    const user = userEvent.setup();
    let status: Schemas['OrderStatus'] = 'SENT';
    const server = clinicServer({
      [`GET ${API}`]: lateOrder(() => clinicOrder({ status })),
      [`POST ${API}/resend-link`]: () => { status = 'ACCEPTED'; return refusal(409, 'ORDER_STATE_CONFLICT',
        "The patient's link is only for an order still waiting for its lab"); },
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Send the link' }));
    await waitFor(() => expect(server.called(`GET ${API}`).length).toBe(2));
    expect(await screen.findByText(/The patient's link is only for an order still waiting for its lab/)).toBeInTheDocument();
  });
});

describe('Z-3 / UX2-5: a refusal and a success survive the re-read', () => {
  test('cancel_409_says_it_was_not_cancelled_after_the_reread', async () => {
    const user = userEvent.setup();
    let status: Schemas['OrderStatus'] = 'ACCEPTED';
    const server = clinicServer({
      [`GET ${API}`]: lateOrder(() => clinicOrder({ status })),
      [`POST ${API}/cancel`]: () => { status = 'SAMPLE_COLLECTED'; return refusal(409, 'ORDER_STATE_CONFLICT', 'state'); },
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Cancel the order' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, cancel the order' }));
    await waitFor(() => expect(server.called(`GET ${API}`).length).toBe(2));
    await new Promise((r) => { setTimeout(r, DELAY + 30); });
    expect(await screen.findByText(/The order was NOT cancelled/)).toBeInTheDocument();
    expect(screen.getAllByText('Sample collected').length).toBeGreaterThan(0);
  });

  test('abha_saved_message_survives_the_reread', async () => {
    const user = userEvent.setup();
    let reads = 0;
    clinicServer({
      [`GET ${API}/abha`]: () => { reads += 1; return reads === 1 ? json(200, abhaView())
        : late(() => json(200, abhaView({ abha_mask: 'xx-xxxx-xxxx-9999' }))); },
      [`PATCH ${API}/abha`]: () => json(200, abhaView({ abha_mask: 'xx-xxxx-xxxx-9999' })),
    });
    renderAt(PATH);
    const form = await screen.findByRole('form', { name: 'Add or correct the ABHA on this order' });
    await user.type(within(form).getByLabelText(/ABHA number/), '91-4455-6677-9999');
    await user.click(within(form).getByRole('button', { name: 'Save the ABHA' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /Yes, save it/ }));
    expect(await screen.findByText('xx-xxxx-xxxx-9999')).toBeInTheDocument();
    expect(screen.getByText('Saved.')).toBeInTheDocument();
  });
});

describe('Z-4 / UX2-18: the ABHA number is read back, and Enter never patches', () => {
  test('enter_in_the_abha_number_never_patches', async () => {
    const user = userEvent.setup();
    const server = clinicServer({ [`PATCH ${API}/abha`]: () => json(200, abhaView()) });
    renderAt(PATH);
    const form = await screen.findByRole('form', { name: 'Add or correct the ABHA on this order' });
    await user.type(within(form).getByLabelText(/ABHA number/), '91-4455-6677-9999{Enter}');
    await new Promise((r) => { setTimeout(r, 50); });
    expect(server.called(`PATCH ${API}/abha`)).toHaveLength(0);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  test('the_abha_save_reads_the_number_back_in_groups_first', async () => {
    const user = userEvent.setup();
    const server = clinicServer({ [`PATCH ${API}/abha`]: () => json(200, abhaView()) });
    renderAt(PATH);
    const form = await screen.findByRole('form', { name: 'Add or correct the ABHA on this order' });
    await user.type(within(form).getByLabelText(/ABHA number/), '91445566779999');
    await user.click(within(form).getByRole('button', { name: 'Save the ABHA' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent("91-4455-6677-9999 — is this the patient's ABHA number?");
    expect(server.called(`PATCH ${API}/abha`)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: /Yes, save it/ }));
    await waitFor(() => expect(server.called(`PATCH ${API}/abha`)).toHaveLength(1));
  });
});

describe('Z-16 / API2-8: what the viewer may do decides each action', () => {
  test('colleague_sees_no_abha_correction', async () => {
    // Kills mutant ME (AbhaPanel mayAct={true}).
    clinicServer({}, { order: clinicOrder({ doctor: { id: 'd2', full_name: 'Dr. Colleague' },
      viewer_actions: { may_cancel: true, may_resend: true, may_acknowledge: true, may_correct_abha: false } }) });
    renderAt(PATH);
    await screen.findByTestId('abha-panel');
    await screen.findByText('xx-xxxx-xxxx-1234');
    expect(screen.queryByRole('form', { name: 'Add or correct the ABHA on this order' })).toBeNull();
  });

  test('each_action_follows_its_own_flag', async () => {
    // Kills MB (cancel ignoring may_cancel) and MC (resend ignoring may_resend): today the three flags are always
    // equal on the server; this pins each button to its own flag for the day one route's roles change.
    clinicServer({}, { order: clinicOrder({ status: 'SENT',
      viewer_actions: { may_cancel: false, may_resend: true, may_acknowledge: true, may_correct_abha: true } }) });
    const first = renderAt(PATH);
    expect(await screen.findByRole('button', { name: 'Text the patient a new link' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel the order' })).toBeNull();
    first.unmount();
    vi.unstubAllGlobals();
    clinicServer({}, { order: clinicOrder({ status: 'SENT',
      viewer_actions: { may_cancel: true, may_resend: false, may_acknowledge: true, may_correct_abha: true } }) });
    renderAt(PATH);
    expect(await screen.findByRole('button', { name: 'Cancel the order' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Text the patient a new link' })).toBeNull();
  });
});

describe('Z-2 / Z-6: the clinic reads the PDF warning and the critical box words by cause', () => {
  async function show(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole('button', { name: /Show results/ }));
    return screen.findByTestId('results');
  }

  test('clinic_cumulative_report_names_the_withdrawn_test_beside_its_pdf_without_a_date', async () => {
    const user = userEvent.setup();
    clinicServer({ [`GET ${API}/results`]: () => json(200, clinicResults({ reports: [clinicReport({ id: R2, version: 2,
      tests: ['CBC', 'HBA1C'], repeated_tests: ['HBA1C'], values: [clinicValue()],
      corrected_later: [{ test: 'HBA1C', change: 'WITHDRAWN', corrected_on: null, correction_report_id: null }] })] })) });
    renderAt(PATH);
    const panel = await show(user);
    const warning = within(panel).getByText('This PDF also prints HbA1c, which was withdrawn — ignore that value in the PDF.');
    const pdf = within(panel).getByRole('button', { name: /report PDF/ });
    expect(warning.compareDocumentPosition(pdf) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test('critical_panel_on_a_valueless_replacement_never_says_the_lab_flagged_nothing', async () => {
    const user = userEvent.setup();
    const v1 = clinicReport({ id: R1, version: 1, status: 'SUPERSEDED', superseded_at: '2026-12-03T07:00:00Z',
      superseded_by_report_id: R2, critical: true, critical_ticked: true, values: [clinicValue({ test_code: 'K',
        value_quantity: '7.2', unit: 'mmol/L', reference_low: '3.5', reference_high: '5.0', flag: 'CRITICAL_HIGH' })] });
    const v2 = clinicReport({ id: R2, version: 2, kind: 'CORRECTION', corrects_report_id: R1, correction_reason: 'VALUE_ERROR',
      critical: true, critical_ticked: true, values: [] });
    clinicServer({ [`GET ${API}/results`]: () => json(200, clinicResults({ reports: [v2, v1] })) },
      { order: clinicOrder({ status: 'REPORT_READY', critical_unacknowledged: true, critical_alert: clinicAlert({ report_id: R1 }) }) });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: /Show the critical result/ }));
    expect(await within(panel).findByText('The replacing version has no typed values — read its PDF.')).toBeInTheDocument();
    expect(within(panel).queryByText(/without flagging a single value/)).toBeNull();
  });

  test('the_acknowledge_dialog_is_outside_the_alert_region', async () => {
    const user = userEvent.setup();
    clinicServer({ [`GET ${API}/results`]: () => json(200, clinicResults({ reports: [clinicReport({ critical: true,
      values: [clinicValue({ flag: 'CRITICAL_HIGH' })] })] })) },
    { order: clinicOrder({ status: 'REPORT_READY', critical_unacknowledged: true, critical_alert: clinicAlert() }) });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: /Show the critical result/ }));
    await user.click(await within(panel).findByRole('button', { name: /acknowledge/i }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog.closest('[role="alert"]')).toBeNull();
  });
});
