import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { AbdmStatus, AbdmRequests, AbdmRequestRow, AbdmCallbacks, AbdmLabs, AbdmLinkedThenWithdrawn, AbdmDeclinedAfterLink, AbdmRetried, AbdmLabProfileSaved, WrongAbhaMarked, AbdmRequestStatus } from '../../api/admin-types';
import { expectNoAxeViolations } from '../../test/axe';
import { operatorServer } from '../../test/operator';
import type { Op } from '../../text/operator';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const ORDER = '0a0a0a0a-0000-4000-8000-000000000009';
/** Web review r3 (UX3-10): the wrong-ABHA mark reads the order's support view first. */
const SUPPORT_READ: Record<string, Handler> = { [`GET /api/v1/admin/orders/${ORDER}`]: () => json(200, {
  id: ORDER, short_ref: '0A0A0A0A', order_kind: 'LAB', status: 'COMPLETED', status_changed_at: '2026-12-03T05:00:00Z',
  created_at: '2026-12-02T05:00:00Z', door: 'DASHBOARD', attention: null, sender_member_id: 'lab-1', clinic_member_id: null,
  lab_member_id: null, critical_alert: null, sends: [], events: [] } satisfies Op['SupportOrder']) };
function status(over: Partial<AbdmStatus> = {}): AbdmStatus {
  return { enabled: true, environment: 'sandbox', hosts: { gateway: 'OK', abha: 'PAUSED' }, clock_skew: false,
    host_db_clock_gap_seconds: 0.4, requests: { QUEUED: 0, SENDING: 0, ACCEPTED: 0, ANSWERED: 0, DONE: 12, FAILED: 1,
      DROPPED_BY_GATE: 0, NO_ANSWER: 2, EXPIRED_THROTTLED: 1 }, dropped_last_24h: { BAD_SIGNATURE: 3, UNKNOWN_REQUEST: 1 },
    waiting_publications: 4, callback_token_verify: true, ...over };
}
const REQ = (id: string, st: AbdmRequestStatus, op = 'LINK_CARE_CONTEXT'): AbdmRequestRow => ({ id, op, status: st, facility_id: 'IN2900000001',
  order_id: ORDER, attempts: 3, http_status: 500, error_code: 'ABDM-1000', error_action: 'RETRY', last_error: null,
  created_at: '2026-12-03T08:35:00Z', sent_at: null, retry_of_request_id: null });

function abdm(extra: Record<string, Handler> = {}, s: Partial<AbdmStatus> = {}) {
  return operatorServer({
    'GET /api/v1/admin/abdm/status': () => json(200, status(s)),
    'GET /api/v1/admin/abdm/requests': (c) => {
      // Each table asks for one status (FAILED, NO_ANSWER, DROPPED_BY_GATE, EXPIRED_THROTTLED): the row echoes it.
      const st = (new URL(c.url, 'http://x').searchParams.get('status') ?? '') as AbdmRequestStatus;
      return json(200, { items: [REQ(`r-${st}`, st)], total: 1 } satisfies AbdmRequests);
    },
    'GET /api/v1/admin/abdm/callbacks': () => json(200, { items: [{ id: 'cb1', kind: 'on-discover', status: 'DROPPED',
      drop_reason: 'BAD_SIGNATURE', facility_header: null, received_at: '2026-12-03T08:00:00Z', request_id: null,
      response_request_id: null, attempts: 0, last_error: null }], total: 1 } satisfies AbdmCallbacks),
    'GET /api/v1/admin/abdm/labs': () => json(200, { items: [
      { member_id: 'lab-1', facility_id: 'IN2900000001', ready: true, missing: [], hip_name_set: true, bridge_is_hip: true,
        bridge_checked_at: null, dpa_recorded: true, hfr_id_conflict: null },
      { member_id: 'lab-2', facility_id: 'IN2900000002', ready: false, missing: ['NO_HIP_NAME', 'NO_DPA'], hip_name_set: false,
        bridge_is_hip: false, bridge_checked_at: null, dpa_recorded: false, hfr_id_conflict: { hfr_id: 'IN2900000002', held_by: 'lab-7' } },
    ], total: 2 } satisfies AbdmLabs),
    'GET /api/v1/admin/abdm/linked-then-withdrawn': () => json(200, { items: [
      { care_context_id: 'cc1', order_id: 'o-wrong', lab_id: 'lab-1', root_report_id: 'r1', withdrawal_reason: 'WRONG_PATIENT', at: '2026-12-02T08:00:00Z' },
      { care_context_id: 'cc2', order_id: 'o-dup', lab_id: 'lab-1', root_report_id: 'r2', withdrawal_reason: 'DUPLICATE', at: '2026-12-03T08:00:00Z' },
    ], total: 2 } satisfies AbdmLinkedThenWithdrawn),
    'GET /api/v1/admin/abdm/declined-after-link': () => json(200, { items: [
      { care_context_id: 'cc3', order_id: 'o-declined', lab_id: 'lab-2', at: '2026-12-03T06:00:00Z' },
    ], total: 1 } satisfies AbdmDeclinedAfterLink),
    ...extra,
  });
}

describe('operator ABDM page', () => {
  test('status_shows_switch_environment_hosts_pauses_and_clock_gap', async () => {
    abdm();
    renderAt('/operator/abdm');
    expect(await screen.findByTestId('abdm-switch')).toHaveTextContent('On');
    expect(screen.getByText('sandbox')).toBeInTheDocument();
    expect(screen.getByTestId('host-abha')).toHaveTextContent('Paused after errors (backing off)');
    expect(screen.getByTestId('host-gateway')).toHaveTextContent('Working');
    expect(screen.getByTestId('clock-gap')).toHaveTextContent('0.4 s');
    expect(screen.getByText('4 reports waiting to be published')).toBeInTheDocument();
    expect(screen.queryByTestId('clock-skew')).toBeNull();
  });

  test('abdm_off_is_said', async () => {
    abdm({}, { enabled: false });
    renderAt('/operator/abdm');
    expect(await screen.findByTestId('abdm-switch')).toHaveTextContent('Off — nothing is sent to ABDM');
  });

  test('clock_skew_alarm_is_prominent', async () => {
    abdm({}, { clock_skew: true, host_db_clock_gap_seconds: 944, hosts: { gateway: 'CLOCK_SKEW' } });
    renderAt('/operator/abdm');
    const alarm = await screen.findByTestId('clock-skew');
    expect(alarm).toHaveAttribute('role', 'alert');
    expect(alarm).toHaveClass('tone-critical');
    expect(alarm).toHaveTextContent(/CLOCK SKEW/);
    // The alarm comes first on the page, before the switch.
    expect(alarm.compareDocumentPosition(screen.getByTestId('abdm-switch')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByTestId('host-gateway')).toHaveTextContent('Paused: clock skew');
  });

  test('requests_failed_and_no_answer_offer_retry_with_an_idempotency_key', async () => {
    const user = userEvent.setup();
    const server = abdm({ 'POST /api/v1/admin/abdm/requests/r-FAILED/retry': () => json(201, { request_id: 'r-new',
      retry_of_request_id: 'r-FAILED' } satisfies AbdmRetried) });
    renderAt('/operator/abdm');
    const retry = await screen.findByRole('button', { name: 'Send LINK_CARE_CONTEXT again' });
    await user.click(retry);
    expect(await screen.findByText('Sent again as a new request.')).toBeInTheDocument();
    const call = server.called('POST /api/v1/admin/abdm/requests/r-FAILED/retry')[0]!;
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
    await user.selectOptions(screen.getAllByLabelText('Status')[0]!, 'NO_ANSWER');
    expect(await screen.findByRole('button', { name: 'Send LINK_CARE_CONTEXT again' })).toBeInTheDocument();
    await user.selectOptions(screen.getAllByLabelText('Status')[0]!, 'DROPPED_BY_GATE');
    await waitFor(() => expect(screen.getByText('Stopped before sending (a rule refused it)', { selector: 'td' })).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: 'Send LINK_CARE_CONTEXT again' })).toBeNull();
  });

  test('a_retry_after_a_lost_answer_reuses_the_key_and_already_retried_is_shown', async () => {
    // Web review r1, Y-3: the key is kept across a lost answer (network failure) and ends with a definite answer.
    const user = userEvent.setup();
    let calls = 0;
    const server = abdm({ 'POST /api/v1/admin/abdm/requests/r-FAILED/retry': () => {
      calls += 1;
      return calls === 1 ? Promise.reject(new TypeError('network'))
        : refusal(409, 'ALREADY_RETRIED', 'This request was already re-sent; retry the newer request instead');
    } });
    renderAt('/operator/abdm');
    const retry = await screen.findByRole('button', { name: 'Send LINK_CARE_CONTEXT again' });
    await user.click(retry);
    expect(await screen.findByText(/could not reach the service/)).toBeInTheDocument();
    await user.click(retry);
    // Web review r2 (API2-26): the row is then marked re-sent (the button goes) — the API's words or ours.
    expect((await screen.findAllByText(/already re-sent/i)).length).toBeGreaterThan(0);
    const [a, b] = server.called('POST /api/v1/admin/abdm/requests/r-FAILED/retry');
    expect(a!.headers.get('Idempotency-Key')).toBe(b!.headers.get('Idempotency-Key'));
  });

  test('expired_throttled_and_clock_skew_rows_labelled', async () => {
    const user = userEvent.setup();
    abdm({}, { hosts: { gateway: 'CLOCK_SKEW' } });
    renderAt('/operator/abdm');
    await screen.findByTestId('host-gateway');
    await user.selectOptions(screen.getAllByLabelText('Status')[0]!, 'EXPIRED_THROTTLED');
    expect(await screen.findByText('Expired while ABDM was throttling — never sent', { selector: 'td' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send LINK_CARE_CONTEXT again' })).toBeInTheDocument();
    expect(screen.getByTestId('host-gateway')).toHaveTextContent('Paused: clock skew');
  });

  test('dropped_callbacks_by_reason', async () => {
    abdm();
    renderAt('/operator/abdm');
    const dropped = await screen.findByTestId('dropped');
    expect(within(dropped).getAllByRole('listitem').map((l) => l.textContent)).toEqual(['BAD_SIGNATURE: 3', 'UNKNOWN_REQUEST: 1']);
    expect(await screen.findByText('on-discover')).toBeInTheDocument();
  });

  test('labs_show_readiness_missing_and_hfr_conflict', async () => {
    abdm();
    renderAt('/operator/abdm');
    expect(await screen.findByTestId('lab-lab-1')).toHaveTextContent('Ready');
    const two = screen.getByTestId('lab-lab-2');
    expect(two).toHaveTextContent('Not ready: no patient-facing name, no data-processing agreement');
    expect(two).toHaveTextContent('HFR id IN2900000002 is also held by member lab-7');
  });

  test('lab_profile_hip_name_pattern_and_dpa', async () => {
    const user = userEvent.setup();
    const server = abdm({ 'PUT /api/v1/admin/abdm/labs/lab-2': () => json(200, { member_id: 'lab-2', ready: false,
      missing: [] } satisfies AbdmLabProfileSaved) });
    renderAt('/operator/abdm');
    const lab = await screen.findByTestId('lab-lab-2');
    await user.click(within(lab).getByRole('button', { name: "Set this lab's ABDM details" }));
    const form = within(lab).getByRole('form');
    await user.type(within(form).getByLabelText(/^Patient-facing name/), 'Hill-Lab!');
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    expect(await within(form).findByText('Use up to 15 letters, digits and spaces.')).toBeInTheDocument();
    await user.clear(within(form).getByLabelText(/^Patient-facing name/));
    await user.type(within(form).getByLabelText(/^Patient-facing name/), 'Hill Lab');
    await user.type(within(form).getByLabelText(/^Agreement reference/), 'DPA/2026/7');
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    expect(await within(form).findByText('Give both the signing date and the reference.')).toBeInTheDocument();
    expect(server.called('PUT /api/v1/admin/abdm/labs/lab-2')).toHaveLength(0);
    await user.type(within(form).getByLabelText(/^Data-processing agreement signed on/), '2026-11-30');
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    // Web review r2 (SEC2-4): asked first, naming the lab.
    await user.click(within(screen.getByRole('dialog', { name: "Save this lab's ABDM details?" })).getByRole('button', { name: 'Yes, save' }));
    await waitFor(() => expect(server.called('PUT /api/v1/admin/abdm/labs/lab-2')).toHaveLength(1));
    expect(server.called('PUT /api/v1/admin/abdm/labs/lab-2')[0]!.body)
      .toEqual({ hip_name: 'Hill Lab', dpa_signed_on: '2026-11-30', dpa_reference: 'DPA/2026/7' });
  });

  test('linked_then_withdrawn_lists_wrong_patient_first', async () => {
    abdm();
    renderAt('/operator/abdm');
    const table = await screen.findByTestId('linked-withdrawn');
    const rows = within(table).getAllByRole('row').slice(1);
    expect(within(rows[0]!).getByText('o-wrong')).toBeInTheDocument();
    expect(within(rows[0]!).getByText('Entered for the wrong patient').closest('strong')).not.toBeNull();
    expect(within(rows[1]!).getByText('A duplicate of another report')).toBeInTheDocument();
  });

  test('declined_after_link_listed', async () => {
    abdm();
    renderAt('/operator/abdm');
    expect(within(await screen.findByTestId('declined-after-link')).getByText('o-declined')).toBeInTheDocument();
  });

  test('wrong_abha_takes_a_reason_code_only_and_confirms', async () => {
    const user = userEvent.setup();
    const server = abdm({ ...SUPPORT_READ, [`POST /api/v1/admin/abdm/orders/${ORDER}/wrong-abha`]: () => json(200, { order_id: ORDER,
      care_contexts_marked: 2, bindings_released: 1, transfers_cancelled: 1, abdm_unlink: 'NOT_SENT_PART_B' } satisfies WrongAbhaMarked) });
    renderAt('/operator/abdm');
    const box = (await screen.findByRole('heading', { name: "Mark an order's ABHA as another person's" })).closest('section')!;
    expect(within(box).queryByRole('textbox', { name: /note|reason/i })).toBeNull();   // no free text
    await user.type(within(box).getByLabelText(/^Order id/), ORDER);
    await user.selectOptions(within(box).getByLabelText(/^Reason/), 'PATIENT_REPORTED');
    await user.click(within(box).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    const dialog = await screen.findByRole('dialog', { name: "Mark this order's ABHA as wrong?" });
    expect(server.called(`POST /api/v1/admin/abdm/orders/${ORDER}/wrong-abha`)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    expect(await within(box).findByText(/2 links marked, 1 bindings released, 1 transfers cancelled/)).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/abdm/orders/${ORDER}/wrong-abha`)[0]!.body).toEqual({ reason_code: 'PATIENT_REPORTED' });
  });

  test('nothing_bound_and_link_in_flight_409_explained', async () => {
    const user = userEvent.setup();
    let code = 'NOTHING_BOUND';
    abdm({ ...SUPPORT_READ, [`POST /api/v1/admin/abdm/orders/${ORDER}/wrong-abha`]: () => refusal(409, code, 'x') });
    renderAt('/operator/abdm');
    const box = (await screen.findByRole('heading', { name: "Mark an order's ABHA as another person's" })).closest('section')!;
    await user.type(within(box).getByLabelText(/^Order id/), ORDER);
    await user.selectOptions(within(box).getByLabelText(/^Reason/), 'LAB_REPORTED');
    await user.click(within(box).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    // Said INSIDE the dialog, which stays open for a retry or a cancel (web review r1, Y-7).
    expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent('not bound or linked to any ABHA');
    code = 'LINK_IN_FLIGHT';
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    await waitFor(() => expect(within(screen.getByRole('dialog')).getByRole('alert')).toHaveTextContent('being made right now'));
  });

  test('abdm_page_is_axe_clean', async () => {
    abdm({}, { clock_skew: true });
    const { container } = renderAt('/operator/abdm');
    await screen.findByTestId('linked-withdrawn');
    await screen.findByTestId('lab-lab-2');
    await expectNoAxeViolations(container);
  });
});
