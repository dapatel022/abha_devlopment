import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { clinicAlert, clinicOrder, clinicReport, clinicResults, clinicServer, clinicValue, ORDER_ID, R1, R2 } from '../../test/clinic';
import { DOCTOR_M, STAFF_M } from '../../test/people';
import { renderAt } from '../../test/render';
import { SENTINEL } from '../../test/sentinels';
import { json, type Handler } from '../../test/server';
import { clearTestNames } from '../../ui/testNames';

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

const PATH = `/orders/${ORDER_ID}`;
const API = `/api/v1/orders/${ORDER_ID}`;
const SHOW = 'Show results — this records that you reviewed them';

const CORRECTED = clinicResults({ reports: [
  clinicReport({ id: R1, version: 1, status: 'SUPERSEDED', superseded_at: '2026-12-03T07:00:00Z', superseded_by_report_id: R2,
    values: [clinicValue({ value_quantity: '1.35', flag: 'CRITICAL_LOW' })] }),
  clinicReport({ id: R2, version: 2, kind: 'CORRECTION', corrects_report_id: R1, correction_reason: 'TRANSCRIPTION_ERROR',
    correction_note: 'Decimal point', created_at: '2026-12-03T07:00:00Z', values: [clinicValue({ value_quantity: '13.50' })] }),
] });

function setup(results: Schemas['ResultsOut'] = clinicResults(), over: Record<string, Handler> = {},
  opts: Parameters<typeof clinicServer>[1] = {}) {
  return clinicServer({ [`GET ${API}/results`]: () => json(200, results), ...over },
    { order: clinicOrder({ status: 'REPORT_READY', results: { tests_reported: ['CBC'], tests_pending: ['HBA1C'],
      report_count: results.reports.length, current_report_ids: [] } }), ...opts });
}

async function show(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: SHOW }));
  return screen.findByTestId('results');
}

describe('results on the clinic order page', () => {
  test('results_read_only_on_the_press_never_on_focus_timer_or_poll', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    await screen.findByRole('button', { name: SHOW });
    await waitFor(() => expect(server.called(`GET ${API}/seq`).length).toBeGreaterThanOrEqual(1));
    fireEvent.focus(window);
    fireEvent(document, new Event('visibilitychange'));
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(server.called(`GET ${API}/results`)).toHaveLength(0);   // kills: auto-reading results (E-7)
    await show(user);
    expect(server.called(`GET ${API}/results`)).toHaveLength(1);
  });

  test('show_results_button_says_it_records_the_review', async () => {
    setup();
    renderAt(PATH);
    expect(await screen.findByRole('button', { name: SHOW })).toBeInTheDocument();
    expect(screen.getByText(/Opening the results tells the network you have reviewed them/)).toBeInTheDocument();
  });

  test('results_as_of_time_shown', async () => {
    const user = userEvent.setup();
    setup();
    renderAt(PATH);
    const panel = await show(user);
    expect(within(panel).getByText(/^Results as of \d{2}:\d{2} IST$/)).toBeInTheDocument();
  });

  test('correction_notice_survives_flag_cleared', async () => {
    const user = userEvent.setup();
    setup(CORRECTED, {}, { order: clinicOrder({ status: 'REPORT_READY', open_flags: [], attention: null }) });
    renderAt(PATH);
    const panel = await show(user);
    // kills: deriving the notice from attention / open_flags (empty here — the flag was cleared by an earlier review)
    expect(within(panel).getByText('Corrected on 3 Dec 2026: A value was copied wrongly')).toBeInTheDocument();
    expect(within(panel).getByText('Decimal point')).toBeInTheDocument();
  });

  test('correction_notice_shown_when_critical_outranks', async () => {
    const user = userEvent.setup();
    setup(CORRECTED, {}, { order: clinicOrder({ status: 'REPORT_READY', attention: 'CRITICAL_RESULT',
      open_flags: ['CRITICAL_RESULT'], critical_unacknowledged: true, critical_alert: clinicAlert({ report_id: R2 }) }) });
    renderAt(PATH);
    expect(await screen.findByText('A critical result has not been acknowledged yet.')).toBeInTheDocument();
    const panel = await show(user);
    expect(within(panel).getByText('Corrected on 3 Dec 2026: A value was copied wrongly')).toBeInTheDocument();
  });

  test('current_version_first', async () => {
    const user = userEvent.setup();
    setup(CORRECTED);
    renderAt(PATH);
    const panel = await show(user);
    const versions = within(panel).getAllByTestId(/^version-/).map((e) => e.getAttribute('data-testid'));
    expect(versions).toEqual(['version-2', 'version-1']);   // the server sent v1 first; the current one leads
  });

  test('superseded_values_are_collapsed_and_marked_do_not_use', async () => {
    const user = userEvent.setup();
    setup(CORRECTED);
    renderAt(PATH);
    const panel = await show(user);
    const old = within(panel).getByTestId('version-1');
    expect(old.tagName).toBe('DETAILS');
    expect(old).not.toHaveAttribute('open');                // collapsed: kills versions rendered flat
    expect(within(old).getByText('Replaced on 3 Dec 2026 by version 2 — do not use')).toBeInTheDocument();
    expect(old.querySelector('.value-superseded')).not.toBeNull();
    expect(within(old).getAllByText('replaced').length).toBeGreaterThanOrEqual(1);
    expect(within(old).getByText('1.35 g/dL')).toBeInTheDocument();
  });

  test('withdrawn_report_is_a_marker_only', async () => {
    const user = userEvent.setup();
    setup(clinicResults({ reports: [clinicReport({ id: R1, status: 'WITHDRAWN', file_id: null, size_bytes: null, values: [],
      withdrawn_at: '2026-12-03T08:00:00Z', withdrawal_reason: 'WRONG_PATIENT', withdrawal_note: SENTINEL, comment: SENTINEL })] }));
    renderAt(PATH);
    const panel = await show(user);
    const marker = within(panel).getByTestId('version-1');
    expect(marker).toHaveTextContent('Version 1 was withdrawn on 3 Dec 2026 as entered in error: Entered for the wrong patient.');
    expect(within(marker).queryByRole('button', { name: /PDF/ })).toBeNull();
    expect(marker.querySelector('.result-value')).toBeNull();
    expect(document.body.textContent).not.toContain(SENTINEL);
  });

  test('values_show_test_name_flag_words_unit_and_range', async () => {
    const user = userEvent.setup();
    clearTestNames();
    setup(clinicResults({ reports: [clinicReport({ values: [clinicValue({ test_code: 'HBA1C', value_quantity: '8.1', unit: '%',
      reference_low: null, reference_high: '5.6', flag: 'HIGH' })] })] }), {
      'GET /api/v1/catalogue/tests': () => json(200, { items: [{ id: 't', code: 'HBA1C', name: 'HbA1c', components: [],
        is_panel: false, loinc_code: null, retired: false, specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' }], total: 1 } satisfies Schemas['CataloguePage']),
    });
    renderAt(PATH);
    const panel = await show(user);
    const value = panel.querySelector('.result-value') as HTMLElement;
    expect(await within(value).findByText('HbA1c')).toBeInTheDocument();
    expect(within(value).getByText('8.1 %')).toBeInTheDocument();
    expect(within(value).getByText('5.6 or less %')).toBeInTheDocument();
    expect(within(value).getByText('High')).toBeInTheDocument();
  });

  test('repeated_tests_and_corrected_later_marks', async () => {
    const user = userEvent.setup();
    // API shape (web review r2): a cumulative report repeating HBA1C carries no HBA1C value; the mark names the ORDERED test.
    setup(clinicResults({ reports: [clinicReport({ tests: ['CBC', 'HBA1C'], repeated_tests: ['HBA1C'], corrected_later: [
      { test: 'HBA1C', change: 'CORRECTED', corrected_on: '2026-12-03T09:00:00Z', correction_report_id: R2 }] })] }));
    renderAt(PATH);
    const panel = await show(user);
    expect(within(panel).getByText('Printed again in this report, unchanged from an earlier one: HBA1C')).toBeInTheDocument();
    // Z-2: by the test's NAME, beside the PDF
    expect(within(panel).getByText('This PDF also prints HbA1c, which was corrected on 3 Dec 2026 — see the newer report.'))
      .toBeInTheDocument();
  });

  test('tests_not_performed_with_reasons', async () => {
    const user = userEvent.setup();
    setup(clinicResults({ tests_not_performed: [{ code: 'HBA1C', reason: 'SAMPLE_UNSUITABLE', note: 'Clotted',
      at: '2026-12-03T09:00:00Z' }] }));
    renderAt(PATH);
    const panel = await show(user);
    expect(within(panel).getByText(/HbA1c: The sample was not suitable \(3 Dec 2026\)/)).toBeInTheDocument();
    expect(within(panel).getByText('Clotted')).toBeInTheDocument();
  });

  test('late_result_flag_text', async () => {
    setup(clinicResults(), {}, { order: clinicOrder({ status: 'COMPLETED', open_flags: ['LATE_RESULT'], attention: 'LATE_RESULT' }) });
    renderAt(PATH);
    expect(await screen.findByText('A result arrived after the order was completed.')).toBeInTheDocument();
  });

  test('fixed_patient_header_on_the_results_view', async () => {
    const user = userEvent.setup();
    setup();
    renderAt(PATH);
    const panel = await show(user);
    const header = panel.querySelector('.patient-header') as HTMLElement;
    expect(header).not.toBeNull();
    expect(header).toHaveTextContent('Meera Iyer');
    expect(header).toHaveTextContent('41 years, female');
    expect(header).toHaveTextContent('ABCD-1234');
  });

  test('withdrawal_while_open_shows_changed_banner', async () => {
    const user = userEvent.setup();
    let seq = 2;
    let reads = 0;
    const server = setup(clinicResults(), {
      [`GET ${API}`]: () => { reads += 1; return json(200, clinicOrder({ event_seq: reads > 1 ? 3 : 2, status: 'REPORT_READY' })); },
    }, { seq: () => ({ event_seq: seq, critical_unacknowledged: false } satisfies Schemas['OrderSeq']) });
    renderAt(PATH);
    await show(user);
    expect(screen.queryByText(/This order changed since/)).toBeNull();
    seq = 3;   // a lab withdrawal through the API while the page is open
    // the next poll (30 s) — moved forward by hiding and showing the tab, which polls at once
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    fireEvent(document, new Event('visibilitychange'));
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    fireEvent(document, new Event('visibilitychange'));
    const banner = await screen.findByText(/^This order changed since \d{2}:\d{2} IST\.$/);
    const box = banner.closest('.changed-banner') as HTMLElement;
    expect(within(box).queryByRole('button', { name: /close|dismiss/i })).toBeNull();
    expect(within(box).getByRole('button', { name: 'Reload results (records your review)' })).toBeInTheDocument();
    await user.click(within(box).getByRole('button', { name: 'Reload order' }));
    await waitFor(() => expect(server.called(`GET ${API}`).length).toBe(2));
    await waitFor(() => expect(screen.queryByText(/This order changed since/)).toBeNull());
    expect(server.called(`GET ${API}/results`)).toHaveLength(1);    // reloading the ORDER never reads results
  });
});

describe('the critical result panel', () => {
  const CRIT = clinicResults({ reports: [clinicReport({ critical: true, critical_ticked: true, values: [
    clinicValue({ test_code: 'K', value_quantity: '6.8', unit: 'mmol/L', reference_low: '3.5', reference_high: '5.1', flag: 'CRITICAL_HIGH' }),
    clinicValue({ test_code: 'NA', value_quantity: '140', unit: 'mmol/L', reference_low: '135', reference_high: '145', flag: 'NORMAL' })] })],
  critical_alerts: [clinicAlert()] });
  const ORDER = clinicOrder({ status: 'REPORT_READY', attention: 'CRITICAL_RESULT', open_flags: ['CRITICAL_RESULT'],
    critical_unacknowledged: true, critical_alert: clinicAlert({ escalated_at: '2026-12-03T06:31:00Z', escalated_to: 2 }) });

  test('critical_panel_cannot_be_dismissed', async () => {
    const user = userEvent.setup();
    setup(CRIT, {}, { order: ORDER });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    expect(panel).toHaveAttribute('role', 'alert');
    expect(panel).toHaveAttribute('aria-live', 'assertive');
    expect(within(panel).getByText(/Raised/)).toHaveTextContent('3 Dec 2026, 11:30 IST');
    expect(within(panel).getByText(/Escalated: 2 people/)).toHaveTextContent('12:01 IST');
    expect(within(panel).queryByRole('button', { name: /close|dismiss/i })).toBeNull();
    await user.keyboard('{Escape}');
    expect(screen.getByTestId('critical-panel')).toBeInTheDocument();
  });

  test('acknowledge_offered_only_after_the_critical_values_are_shown', async () => {
    const user = userEvent.setup();
    const server = setup(CRIT, {}, { order: ORDER });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    // kills: an Acknowledge button rendered before the values (W-13)
    expect(within(panel).queryByRole('button', { name: /acknowledge/i })).toBeNull();
    await user.click(within(panel).getByRole('button', { name: 'Show the critical result (records your review)' }));
    await waitFor(() => expect(server.called(`GET ${API}/results`)).toHaveLength(1));
    const values = await within(panel).findByTestId('critical-values');
    expect(within(values).getByText('6.8 mmol/L')).toBeInTheDocument();
    expect(within(values).getByText('Critical high')).toBeInTheDocument();
    expect(within(values).getByText('3.5 to 5.1 mmol/L')).toBeInTheDocument();
    expect(within(values).queryByText('140 mmol/L')).toBeNull();     // only the critical values
    expect(within(panel).getByText('On report version 1.')).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: 'I have seen this critical result — acknowledge it' })).toBeInTheDocument();
  });

  test('acknowledge_only_for_viewer_may_acknowledge', async () => {
    const user = userEvent.setup();
    setup(CRIT, {}, { m: STAFF_M, order: { ...ORDER, viewer_actions: { may_cancel: true, may_resend: true,
      may_acknowledge: false, may_correct_abha: true } } });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: 'Show the critical result (records your review)' }));
    await within(panel).findByTestId('critical-values');
    // kills: offering it by role
    expect(within(panel).queryByRole('button', { name: /acknowledge/i })).toBeNull();
    expect(within(panel).getByText('Only the ordering doctor or a clinic admin can acknowledge it — tell them now.')).toBeInTheDocument();
  });

  test('acknowledge_posts_and_rereads', async () => {
    const user = userEvent.setup();
    let acked = false;
    const server = setup(CRIT, {
      [`GET ${API}`]: () => json(200, acked ? { ...ORDER, critical_unacknowledged: false, open_flags: [], attention: null,
        critical_alert: clinicAlert({ acknowledged_at: '2026-12-03T06:40:00Z', acknowledged_role: 'DOCTOR' }) } : ORDER),
      [`POST ${API}/critical-alerts/acknowledge`]: () => { acked = true;
        return json(200, { acknowledged: 1, at: '2026-12-03T06:40:00Z', recorded_as: 'ACKNOWLEDGED' } satisfies Schemas['Acknowledged']); },
    }, { order: ORDER });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: 'Show the critical result (records your review)' }));
    await user.click(await within(panel).findByRole('button', { name: 'I have seen this critical result — acknowledge it' }));
    expect(server.called(`POST ${API}/critical-alerts/acknowledge`)).toHaveLength(0);   // asked first
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, acknowledge it' }));
    await waitFor(() => expect(server.called(`POST ${API}/critical-alerts/acknowledge`)).toHaveLength(1));
    await waitFor(() => expect(server.called(`GET ${API}`).length).toBeGreaterThanOrEqual(2));
    expect(await screen.findByText(/Critical result acknowledged by the ordering doctor at/)).toBeInTheDocument();
    expect(screen.queryByRole('alert', { name: /CRITICAL/ })).toBeNull();
  });

  test('the_results_stay_shown_after_acknowledging', async () => {
    // Plan WEB D1 (found by the first live run of e2e/results.spec.ts): acknowledging re-reads the ORDER; the results
    // the doctor just reviewed must stay on screen — not vanish and need a second "Show results" (a second review).
    // The re-read takes 50 ms, as a real network does (an instant answer hid the bug: React never drew "Loading").
    const user = userEvent.setup();
    let acked = false;
    const server = setup(CRIT, {
      [`GET ${API}`]: () => (acked ? new Promise<Response>((ok) => { setTimeout(() => ok(json(200, { ...ORDER,
        critical_unacknowledged: false, open_flags: [], attention: null,
        critical_alert: clinicAlert({ acknowledged_at: '2026-12-03T06:40:00Z', acknowledged_role: 'DOCTOR' }) } satisfies Schemas['OrderOut'])), 50); })
        : json(200, ORDER)),
      [`POST ${API}/critical-alerts/acknowledge`]: () => { acked = true;
        return json(200, { acknowledged: 1, at: '2026-12-03T06:40:00Z', recorded_as: 'ACKNOWLEDGED' } satisfies Schemas['Acknowledged']); },
    }, { order: ORDER });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: 'Show the critical result (records your review)' }));
    expect(await screen.findByTestId('results')).toBeInTheDocument();
    await user.click(await within(panel).findByRole('button', { name: 'I have seen this critical result — acknowledge it' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, acknowledge it' }));
    expect(await screen.findByText(/Critical result acknowledged by the ordering doctor at/)).toBeInTheDocument();
    const results = await screen.findByTestId('results');
    expect(within(results).getByTestId('version-1')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: SHOW })).toBeNull();
    expect(server.called(`GET ${API}/results`)).toHaveLength(1);      // still ONE review
  });

  test('results_shown_for_one_order_are_never_shown_for_another', async () => {
    // The kept results belong to their order id: another order's page starts with "Show results".
    const user = userEvent.setup();
    const OTHER = 'a0000000-0000-4000-8000-0000000000f9';
    setup(clinicResults(), { [`GET /api/v1/orders/${OTHER}`]: () => json(200, clinicOrder({ id: OTHER, status: 'REPORT_READY' })),
      [`GET /api/v1/orders/${OTHER}/seq`]: () => json(200, { event_seq: 1, critical_unacknowledged: false } satisfies Schemas['OrderSeq']),
      [`GET /api/v1/orders/${OTHER}/abha`]: () => json(404, { detail: { code: 'NOT_FOUND', message: 'x', field: null } }) });
    const { router } = renderAt(PATH);
    await show(user);
    await act(async () => { await router.navigate(`/orders/${OTHER}`); });
    expect(await screen.findByRole('button', { name: SHOW })).toBeInTheDocument();
    expect(screen.queryByTestId('results')).toBeNull();
  });

  test('critical_on_a_superseded_report_points_to_the_current_version', async () => {
    const user = userEvent.setup();
    const results = clinicResults({ reports: [
      clinicReport({ id: R1, version: 1, status: 'SUPERSEDED', superseded_at: '2026-12-03T07:00:00Z', superseded_by_report_id: R2,
        critical: true, values: [clinicValue({ test_code: 'K', value_quantity: '9.9', unit: 'mmol/L', flag: 'CRITICAL_HIGH' })] }),
      clinicReport({ id: R2, version: 2, kind: 'CORRECTION', correction_reason: 'VALUE_ERROR', critical: true,
        values: [clinicValue({ test_code: 'K', value_quantity: '6.2', unit: 'mmol/L', flag: 'CRITICAL_HIGH' })] })],
    critical_alerts: [clinicAlert({ report_id: R1 })] });
    setup(results, {}, { order: { ...ORDER, critical_alert: clinicAlert({ report_id: R1 }) } });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: 'Show the critical result (records your review)' }));
    expect(await within(panel).findByText(
      "The alert was raised on version 1, since replaced by version 2 on 3 Dec 2026. The values below are version 2's.")).toBeInTheDocument();
    const values = within(panel).getByTestId('critical-values');
    expect(within(values).getByText('6.2 mmol/L')).toBeInTheDocument();
    expect(within(values).queryByText('9.9 mmol/L')).toBeNull();
  });

  test('closed_reason_withdrawn_text', async () => {
    setup(clinicResults(), {}, { order: clinicOrder({ critical_alert: clinicAlert({ closed_reason: 'WITHDRAWN' }) }) });
    renderAt(PATH);
    expect(await screen.findByText('The critical alert closed: its report was withdrawn as entered in error.')).toBeInTheDocument();
    expect(screen.queryByTestId('critical-panel')).toBeNull();
  });

  test('suspended_clinic_still_opens_results_and_acknowledges', async () => {
    const user = userEvent.setup();
    setup(CRIT, {
      'GET /api/v1/members/me': () => json(200, { kind: 'CLINIC', verification_status: 'APPROVED', suspended: true,
        suspension_reason: 'NON_PAYMENT', reverification_fields: [], reverification_required: false } satisfies Partial<Schemas['MemberProfileOut']>),
    }, { m: DOCTOR_M, order: ORDER });
    renderAt(PATH);
    expect(await screen.findByText(/Your membership is suspended/)).toBeInTheDocument();
    // R-01: kills hiding them for suspended members
    expect(screen.getByRole('button', { name: SHOW })).toBeInTheDocument();
    const panel = screen.getByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: 'Show the critical result (records your review)' }));
    expect(await within(panel).findByRole('button', { name: 'I have seen this critical result — acknowledge it' })).toBeInTheDocument();
  });

  test('results_and_critical_panel_are_axe_clean', async () => {
    const user = userEvent.setup();
    setup(CORRECTED, {}, { order: { ...ORDER, critical_alert: clinicAlert({ report_id: R2 }) } });
    renderAt(PATH);
    const panel = await screen.findByTestId('critical-panel');
    await user.click(within(panel).getByRole('button', { name: 'Show the critical result (records your review)' }));
    await screen.findByTestId('results');
    await expectNoAxeViolations(document.body);
  });
});
