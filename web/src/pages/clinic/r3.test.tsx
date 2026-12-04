/**
 * Web review round 3 — the clinic's order page (rulings AA-1, AA-9; UX3-1, UX3-7, UX3-10, API3-3). Every fixture pairs
 * the order with the results summary the API really sends for those results (`orderWith`, test/clinic.ts); re-reads
 * answer LATE (a real delay, DONT-DO #132).
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { clinicAlert, clinicOrder, clinicReport, clinicResults, clinicServer, clinicValue, orderWith, ORDER_ID, R1, R2 }
  from '../../test/clinic';
import { renderAt } from '../../test/render';
import { json, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const PATH = `/orders/${ORDER_ID}`;
const API = `/api/v1/orders/${ORDER_ID}`;
const DELAY = 60;
const UPDATED = 'The results were updated — read them again.';

function late(r: () => Response, ms = DELAY): Promise<Response> {
  return new Promise((ok) => { setTimeout(() => ok(r()), ms); });
}

/** The order is read again LATE after the first read. */
function lateOrder(orders: () => Schemas['OrderOut'], ms = DELAY): Handler {
  let reads = 0;
  return () => { reads += 1; return reads === 1 ? json(200, orders()) : late(() => json(200, orders()), ms); };
}

function visible() {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
  document.dispatchEvent(new Event('visibilitychange'));
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
  document.dispatchEvent(new Event('visibilitychange'));
}

async function reloadOrderFromTheBanner(user: ReturnType<typeof userEvent.setup>) {
  visible();
  const banner = (await screen.findByText(/^This order changed since/)).closest('.changed-banner') as HTMLElement;
  await user.click(within(banner).getByRole('button', { name: 'Reload order' }));
}

const V1 = clinicResults();       // REPORT_READY, CBC reported (v1, HB 13.50 normal), HBA1C pending
const HBA1C_CRITICAL = clinicReport({ id: R2, version: 2, tests: ['HBA1C'], critical: true, critical_ticked: true,
  values: [clinicValue({ test_code: 'HBA1C', value_quantity: '19.0', unit: '%', reference_low: '4.0', reference_high: '5.6',
    flag: 'CRITICAL_HIGH', interpretation: 'HH' })] });

describe('AA-1 (UX3-1): what the clinic sees is never older than what the order says', () => {
  test('reload_after_a_new_critical_report_shows_its_value_before_acknowledge', async () => {
    const user = userEvent.setup();
    let results = V1;
    let order = orderWith(V1, { event_seq: 5 });
    const server = clinicServer({ [`GET ${API}`]: lateOrder(() => order), [`GET ${API}/results`]: () => json(200, results) },
      { seq: () => ({ event_seq: order.event_seq, critical_unacknowledged: order.critical_unacknowledged }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: /Show results — this records/ }));
    await screen.findByTestId('results');
    // The lab sends v2 (HbA1c 19.0 %, critical); the alert is raised on it.
    results = clinicResults({ status: 'COMPLETED', complete: true, tests_reported: ['CBC', 'HBA1C'], tests_pending: [],
      reports: [clinicReport(), HBA1C_CRITICAL] });
    order = orderWith(results, { event_seq: 6, critical_unacknowledged: true, critical_alert: clinicAlert({ report_id: R2 }) });
    await reloadOrderFromTheBanner(user);
    const panel = await screen.findByTestId('critical-panel');
    // The v1 results are no longer shown as current, and nothing offers "acknowledge" before the value is on screen.
    expect(await screen.findByText(UPDATED)).toBeInTheDocument();
    expect(screen.queryByTestId('results')).toBeNull();
    expect(within(panel).queryByRole('button', { name: /acknowledge/i })).toBeNull();
    expect(within(panel).queryByText(/without flagging/)).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(screen.getByText(UPDATED).closest('[tabindex="-1"]')));
    expect(server.called(`GET ${API}/results`)).toHaveLength(1);        // no read the person did not ask for (W-1)
    await user.click(within(panel).getByRole('button', { name: 'Show the critical result (records your review)' }));
    const values = await within(panel).findByTestId('critical-values');
    expect(within(values).getByText('19.0 %')).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: 'I have seen this critical result — acknowledge it' })).toBeInTheDocument();
  });

  test('reload_after_a_withdrawal_never_shows_the_withdrawn_version_as_current', async () => {
    const user = userEvent.setup();
    let order = orderWith(V1, { event_seq: 5 });
    clinicServer({ [`GET ${API}`]: lateOrder(() => order), [`GET ${API}/results`]: () => json(200, V1) },
      { seq: () => ({ event_seq: order.event_seq, critical_unacknowledged: false }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: /Show results — this records/ }));
    expect(within(await screen.findByTestId('results')).getByText('Version 1 — current')).toBeInTheDocument();
    // The lab withdraws v1 as WRONG_PATIENT: the order goes back to IN_TESTING (its only report withdrawn).
    const withdrawn = clinicResults({ status: 'IN_TESTING', tests_reported: [], tests_pending: ['CBC', 'HBA1C'],
      reports: [clinicReport({ status: 'WITHDRAWN', withdrawn_at: '2026-12-03T07:00:00Z', withdrawal_reason: 'WRONG_PATIENT',
        values: [], file_id: null, size_bytes: null })] });
    order = orderWith(withdrawn, { event_seq: 6 });
    await reloadOrderFromTheBanner(user);
    expect(await screen.findByText(UPDATED)).toBeInTheDocument();
    expect(screen.queryByText('Version 1 — current')).toBeNull();
    expect(screen.queryByText('13.50 g/dL')).toBeNull();
  });

  test('held_results_are_dropped_when_the_results_marker_changes', async () => {
    const user = userEvent.setup();
    let order = orderWith(V1, { event_seq: 5 });
    clinicServer({ [`GET ${API}`]: lateOrder(() => order, 120), [`GET ${API}/results`]: () => json(200, V1) },
      { seq: () => ({ event_seq: order.event_seq, critical_unacknowledged: false }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: /Show results — this records/ }));
    await screen.findByTestId('results');
    // v1 corrected by v2: same report count + 1, another current id.
    const corrected = clinicResults({ reports: [
      clinicReport({ status: 'SUPERSEDED', superseded_at: '2026-12-03T07:00:00Z', superseded_by_report_id: R2 }),
      clinicReport({ id: R2, version: 2, kind: 'CORRECTION', corrects_report_id: R1, correction_reason: 'VALUE_ERROR',
        values: [clinicValue({ value_quantity: '9.10', flag: 'LOW', interpretation: 'L' })] })] });
    order = orderWith(corrected, { event_seq: 6 });
    await reloadOrderFromTheBanner(user);
    // While the re-read is on its way the page shows what it had; once the new order is read, the old results go.
    expect(screen.getByTestId('results')).toBeInTheDocument();
    expect(await screen.findByText(UPDATED)).toBeInTheDocument();
    expect(screen.queryByTestId('results')).toBeNull();
    expect(screen.getByRole('button', { name: /Show results — this records/ })).toBeInTheDocument();
  });

  test('results_read_after_the_order_are_kept_when_the_reread_order_catches_up', async () => {
    // Guard: the results the person read were NEWER than the order on screen (the lab sent v2 in between); the next
    // order read says v2 too — the results are not dropped (kills "only the marker at the time of the read counts").
    const user = userEvent.setup();
    const both = clinicResults({ status: 'COMPLETED', complete: true, tests_reported: ['CBC', 'HBA1C'], tests_pending: [],
      reports: [clinicReport(), clinicReport({ id: R2, version: 2, tests: ['HBA1C'], values: [clinicValue({ test_code: 'HBA1C',
        value_quantity: '5.2', unit: '%', reference_low: '4.0', reference_high: '5.6' })] })] });
    let order = orderWith(V1, { event_seq: 5 });
    clinicServer({ [`GET ${API}`]: lateOrder(() => order), [`GET ${API}/results`]: () => json(200, both) },
      { seq: () => ({ event_seq: order.event_seq, critical_unacknowledged: false }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: /Show results — this records/ }));
    await screen.findByTestId('results');
    order = orderWith(both, { event_seq: 6 });
    await reloadOrderFromTheBanner(user);
    await waitFor(() => expect(screen.queryByText(/^This order changed since/)).toBeNull());
    await new Promise((r) => { setTimeout(r, DELAY * 2); });
    expect(screen.getByTestId('results')).toBeInTheDocument();
    expect(screen.queryByText(UPDATED)).toBeNull();
  });

  test('alert_on_a_corrected_non_critical_report_says_what_happened', async () => {
    // UX3-7: the alert was raised on v1 (potassium 7.2, critical high); v2 corrected the value to 4.2 and holds no
    // critical value. The panel says so — never "the lab ticked this report as critical without flagging".
    const user = userEvent.setup();
    const results = clinicResults({ reports: [
      clinicReport({ status: 'SUPERSEDED', superseded_at: '2026-12-03T07:00:00Z', superseded_by_report_id: R2, critical: true,
        critical_ticked: true, values: [clinicValue({ test_code: 'K', value_quantity: '7.2', unit: 'mmol/L',
          reference_low: '3.5', reference_high: '5.0', flag: 'CRITICAL_HIGH', interpretation: 'HH' })] }),
      clinicReport({ id: R2, version: 2, kind: 'CORRECTION', corrects_report_id: R1, correction_reason: 'VALUE_ERROR',
        values: [clinicValue({ test_code: 'K', value_quantity: '4.2', unit: 'mmol/L', reference_low: '3.5',
          reference_high: '5.0', flag: 'NORMAL' })] })] });
    clinicServer({ [`GET ${API}/results`]: () => json(200, results) },
      { order: orderWith(results, { critical_unacknowledged: true, critical_alert: clinicAlert({ report_id: R1 }) }) });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: /Show the critical result/ }));
    expect(await within(panel).findByText('Version 2 replaced the version this alert was raised on (version 1) and holds '
      + 'no critical value (reason: A value was wrong). Read both before acknowledging.')).toBeInTheDocument();
    const was = within(within(panel).getByTestId('critical-values')).getByText('7.2 mmol/L');
    expect(was.closest('.value-superseded')).not.toBeNull();
    expect(within(panel).queryByText(/without flagging/)).toBeNull();
  });

  test('a_critical_report_with_no_typed_values_says_open_its_pdf_before_acknowledging', async () => {
    const user = userEvent.setup();
    const results = clinicResults({ reports: [clinicReport({ critical: true, critical_ticked: true, values: [] })] });
    clinicServer({ [`GET ${API}/results`]: () => json(200, results) },
      { order: orderWith(results, { critical_unacknowledged: true, critical_alert: clinicAlert({ report_id: R1 }) }) });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: /Show the critical result/ }));
    expect(await within(panel).findByText('This report has no typed values — open its PDF before acknowledging.'))
      .toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: /report PDF/ })).toBeInTheDocument();
  });

  test('a_report_ticked_critical_with_values_but_no_critical_flag_shows_all_its_values', async () => {
    // The real "no critical flag" case: the report the alert points to is on screen and flags nothing critical.
    const user = userEvent.setup();
    const results = clinicResults({ reports: [clinicReport({ critical: true, critical_ticked: true })] });
    clinicServer({ [`GET ${API}/results`]: () => json(200, results) },
      { order: orderWith(results, { critical_unacknowledged: true, critical_alert: clinicAlert({ report_id: R1 }) }) });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: /Show the critical result/ }));
    expect(await within(panel).findByText(/ticked this report as critical without flagging a single value/)).toBeInTheDocument();
    expect(within(within(panel).getByTestId('critical-values')).getByText('13.50 g/dL')).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: /report PDF/ })).toBeInTheDocument();
  });
});

describe('UX3-10: the clinic\'s confirmations name their target', () => {
  test('acknowledge_dialog_names_the_patient_reference_and_test', async () => {
    const user = userEvent.setup();
    const results = clinicResults({ status: 'COMPLETED', complete: true, tests_reported: ['CBC', 'HBA1C'], tests_pending: [],
      reports: [clinicReport(), HBA1C_CRITICAL] });
    clinicServer({ [`GET ${API}/results`]: () => json(200, results) },
      { order: orderWith(results, { critical_unacknowledged: true, critical_alert: clinicAlert({ report_id: R2 }) }) });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: /Show the critical result/ }));
    await user.click(await within(panel).findByRole('button', { name: /acknowledge it/ }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Order ABCD-1234 for Meera Iyer.');
    expect(dialog).toHaveTextContent('HbA1c');
  });

  test('resend_dialog_names_the_patient_and_the_phone', async () => {
    const user = userEvent.setup();
    clinicServer({}, { order: clinicOrder({ status: 'SENT' }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Order ABCD-1234 for Meera Iyer.');
    expect(dialog).toHaveTextContent('98xxxxxx11');
  });

  test('cancel_dialog_names_the_patient', async () => {
    const user = userEvent.setup();
    clinicServer({}, { order: clinicOrder({ status: 'SENT' }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Cancel the order' }));
    expect(await screen.findByRole('dialog', { name: 'Cancel order ABCD-1234 for Meera Iyer?' })).toBeInTheDocument();
  });
});

describe('API3-3: the resend button follows the order\'s real report count', () => {
  test('in_testing_without_a_report_offers_no_link', async () => {
    // The API sends no results summary for an IN_TESTING order without reports (kills R3-M1: purpose from a constant 1).
    clinicServer({}, { order: clinicOrder({ status: 'IN_TESTING', results: null }) });
    renderAt(PATH);
    expect(await screen.findByText(/While the lab has the sample there is no link to send/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Text the patient a new link' })).toBeNull();
  });

  test('in_testing_after_every_report_was_withdrawn_offers_a_results_link', async () => {
    // The route sends a RESULT link in IN_TESTING once a report exists (all withdrawn); the API now sends the summary.
    const withdrawn = clinicResults({ status: 'IN_TESTING', tests_reported: [], tests_pending: ['CBC', 'HBA1C'],
      reports: [clinicReport({ status: 'WITHDRAWN', withdrawn_at: '2026-12-03T07:00:00Z', withdrawal_reason: 'WRONG_FILE',
        values: [], file_id: null, size_bytes: null })] });
    const user = userEvent.setup();
    clinicServer({}, { order: orderWith(withdrawn) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Text the patient a new link' }));
    expect(await screen.findByRole('dialog')).toHaveTextContent('The patient gets a link to see the results.');
  });
});
