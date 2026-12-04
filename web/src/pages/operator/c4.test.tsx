/** Plan WEB C4 (backend B6): the operator's order support view and the text-status pages — ids, states, times and
 *  counts only; never a patient detail. */
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, test, vi } from 'vitest';
import type { OperatorCriticalAlerts } from '../../api/admin-types';
import { expectNoAxeViolations } from '../../test/axe';
import { CLINIC_ID, LAB_ID, operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { SENTINEL } from '../../test/sentinels';
import { json, refusal } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });
// The operator chunk is loaded once before the first test (its lazy import is slow on a loaded host — A21 ruling).
beforeAll(async () => { await import('../../areas/operator/OperatorArea'); }, 120_000);

const ORDER = '0d0d0d0d-0000-4000-8000-0000000000c4';
const SENDER = 'e1100000-0000-4000-8000-0000000000e1';
const ROUTE = `GET /api/v1/admin/orders/${ORDER}`;

function support(over: Partial<Op['SupportOrder']> = {}): Op['SupportOrder'] {
  return {
    id: ORDER, short_ref: '0D0D0D0D', order_kind: 'LAB', status: 'REPORT_READY', status_changed_at: '2026-12-03T09:05:00Z',
    created_at: '2026-12-03T08:35:00Z', door: 'API', sender_member_id: SENDER, clinic_member_id: CLINIC_ID,
    lab_member_id: LAB_ID, attention: 'CRITICAL_RESULT',
    critical_alert: { id: 'a1a1a1a1-0000-4000-8000-000000000001', report_id: 'b2b2b2b2-0000-4000-8000-000000000002',
      raised_at: '2026-12-03T09:00:00Z', escalate_due_at: '2026-12-03T09:30:00Z', escalated_at: '2026-12-03T09:30:00Z',
      acknowledged_at: null, acknowledged_role: null, escalated_to: 0, escalation_reached_nobody: true, closed_reason: null,
      no_doctor: false },
    sends: [{ seq_no: 1, lab_member_id: LAB_ID, sent_at: '2026-12-03T08:40:00Z', ended_at: null, end_reason: null,
      choice_mode: 'ASK_PATIENT', chosen_by: 'PATIENT', evidence: 'PATIENT_LINK_OTP', recollections: 0,
      decline_reason: null, release_reason: null, recollection_reason: null }],
    events: [
      { seq: 1, at: '2026-12-03T08:35:00Z', kind: 'STATUS_CHANGED', from_status: null, to_status: 'AWAITING_PATIENT_CHOICE',
        reason: null, door: 'API', actor_type: 'API_KEY', lab_id: null },
      { seq: 2, at: '2026-12-03T08:40:00Z', kind: 'STATUS_CHANGED', from_status: 'AWAITING_PATIENT_CHOICE', to_status: 'SENT',
        reason: null, door: 'PATIENT_LINK', actor_type: 'PATIENT_LINK', lab_id: LAB_ID },
      { seq: 3, at: '2026-12-03T09:00:00Z', kind: 'CRITICAL_RESULT', from_status: null, to_status: 'REPORT_READY',
        reason: null, door: 'API', actor_type: 'API_KEY', lab_id: LAB_ID },
    ],
    ...over,
  };
}

describe('order support view', () => {
  test('support_view_shows_ids_status_timeline_and_member_links', async () => {
    const server = operatorServer({ [ROUTE]: () => json(200, support()) });
    renderAt(`/operator/orders/${ORDER}`);
    expect(await screen.findByText('0D0D-0D0D')).toBeInTheDocument();
    expect(screen.getByTestId('support-status')).toHaveTextContent('Some results ready');
    // Members are ids with links to their pages — never names the route does not give.
    expect(screen.getByRole('link', { name: SENDER })).toHaveAttribute('href', `/operator/members/${SENDER}`);
    expect(screen.getByRole('link', { name: CLINIC_ID })).toHaveAttribute('href', `/operator/members/${CLINIC_ID}`);
    expect(screen.getAllByRole('link', { name: LAB_ID })[0]).toHaveAttribute('href', `/operator/members/${LAB_ID}`);
    // The critical alert whose escalation reached nobody, in words.
    expect(screen.getByRole('alert')).toHaveTextContent(/reached nobody/i);
    // The timeline in sequence order, IST, with the door.
    const rows = within(screen.getByRole('table', { name: /What happened/ })).getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getAllByRole('cell')[0]!.textContent)).toEqual(['1', '2', '3']);
    expect(rows[1]).toHaveTextContent('3 Dec 2026, 14:10 IST');
    expect(rows[1]).toHaveTextContent("the patient's link");
    // One audited read, on open only.
    expect(server.called(ROUTE)).toHaveLength(1);
  });

  test('support_view_renders_no_patient_fields', async () => {
    // Whatever extra the answer might carry, the page draws only the fields it knows (no free text, no person).
    const leaky = { ...support(), patient: { full_name: SENTINEL, phone_mask: SENTINEL }, clinical_note: SENTINEL,
      tests: [{ code: 'CBC', name: SENTINEL }], prices: [{ code: 'CBC', price_paise: 1 }], note: SENTINEL };
    operatorServer({ [ROUTE]: () => json(200, leaky satisfies Op['SupportOrder']) });
    const { container } = renderAt(`/operator/orders/${ORDER}`);
    await screen.findByText('0D0D-0D0D');
    expect(document.body.textContent).not.toContain(SENTINEL);
    expect(screen.getByText(/No patient detail is shown here/)).toBeInTheDocument();
    await expectNoAxeViolations(container);
  });

  test('a_bad_order_id_reads_nothing_and_not_found_says_so', async () => {
    const server = operatorServer({ [ROUTE]: () => refusal(404, 'ORDER_NOT_FOUND', 'No such order') });
    renderAt('/operator/orders/not-a-uuid');
    expect(await screen.findByText(/not an order id/i)).toBeInTheDocument();
    expect(server.calls.filter((c) => c.path.startsWith('/api/v1/admin/orders'))).toHaveLength(0);
  });

  test('critical_alert_rows_link_to_the_support_view', async () => {
    operatorServer({ 'GET /api/v1/admin/critical-alerts': () => json(200, { items: [{ order_id: ORDER,
      reason: 'UNREACHED', since: '2026-12-03T08:35:00Z', kind: 'DOCTOR_ORDER' }] } satisfies OperatorCriticalAlerts) });
    renderAt('/operator/critical-alerts');
    expect(await screen.findByRole('link', { name: ORDER })).toHaveAttribute('href', `/operator/orders/${ORDER}`);
  });

  test('an_order_id_can_be_typed', async () => {
    const user = userEvent.setup();
    operatorServer({ [ROUTE]: () => json(200, support()),
      'GET /api/v1/admin/critical-alerts': () => json(200, { items: [] } satisfies OperatorCriticalAlerts) });
    const { router } = renderAt('/operator/critical-alerts');
    await user.type(await screen.findByLabelText(/Order id/), ` ${ORDER} `);
    await user.click(screen.getByRole('button', { name: 'Open the order' }));
    expect(router.state.location.pathname).toBe(`/operator/orders/${ORDER}`);
  });
});

describe('text status pages', () => {
  const STATUS = 'GET /api/v1/admin/texts/phone-status';
  const CANCELLED = 'GET /api/v1/admin/texts/cancelled-orders';

  function texts() {
    return operatorServer({
      [STATUS]: () => json(200, { unreadable: 2, key_not_available: 1, rows: [
        { phone_digest: 'a1b2c3d4e5f6', sender_member_id: SENDER, clinic_member_id: CLINIC_ID, held_on: '2026-12-02',
          held_count: 3, state: 'unreadable' },
        { phone_digest: 'f6e5d4c3b2a1', sender_member_id: SENDER, clinic_member_id: null, held_on: '2026-12-03',
          held_count: 1, state: 'summary pending' },
      ], self_links: [], self_link_labs: [], self_link_phones: [] } satisfies Op['PhoneTextStatus']),
      [CANCELLED]: (c) => json(200, { days: Number(new URL(c.url, 'http://x').searchParams.get('days') ?? 7), rows: [
        { sender_member_id: SENDER, phone_digest: '0a1b2c3d4e5f', cancelled: 4 }] } satisfies Op['CancelledOrderStatus']),
    });
  }

  test('texts_page_shows_unreadable_and_key_not_available_first', async () => {
    texts();
    renderAt('/operator/texts');
    const first = await screen.findByRole('alert');
    expect(first).toHaveTextContent('2 held-text rows could not be read');
    expect(first).toHaveTextContent('1 held-text row is under a key this server does not have');
    // Before the table.
    const table = screen.getByRole('table', { name: /Routine texts held/ });
    expect(first.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('a1b2c3d4e5f6');
    expect(rows[0]).toHaveTextContent('Could not be read');
    expect(within(rows[0]!).getByRole('link', { name: SENDER })).toHaveAttribute('href', `/operator/members/${SENDER}`);
  });

  test('cancelled_orders_days_filter', async () => {
    const user = userEvent.setup();
    const server = texts();
    renderAt('/operator/texts');
    await screen.findByRole('table', { name: /Orders cancelled before any lab acted/ });
    expect(server.called(CANCELLED)[0]!.url).toContain('days=7');
    await user.selectOptions(screen.getByLabelText(/In the last/), '30');
    await screen.findByText(/cancelled in the last 30 days/);
    expect(server.called(CANCELLED).at(-1)!.url).toContain('days=30');
  });

  test('texts_pages_are_axe_clean', async () => {
    texts();
    const { container } = renderAt('/operator/texts');
    await screen.findByRole('table', { name: /Routine texts held/ });
    await expectNoAxeViolations(container);
  });
});
