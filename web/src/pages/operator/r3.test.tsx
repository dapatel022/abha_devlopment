/**
 * Web review round 3 — operator pages (rulings AA-8, AA-9; SEC3-4, API3-7, UX3-10). Fixtures follow the operator
 * routes' real shapes (`Op[...]`, generated from the backend).
 */
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, test, vi } from 'vitest';
import { CLINIC_ID, LAB_ID, operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { json, refusal } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });
beforeAll(async () => { await import('../../areas/operator/OperatorArea'); }, 120_000);

const SENDER = 'e1100000-0000-4000-8000-0000000000e1';
const CANCELLED = { 'GET /api/v1/admin/texts/cancelled-orders': () => json(200, { days: 7, rows: [] } satisfies Op['CancelledOrderStatus']) };

function status(over: Partial<Op['PhoneTextStatus']>): Op['PhoneTextStatus'] {
  return { unreadable: 0, key_not_available: 0, rows: [], self_links: [], self_link_labs: [], self_link_phones: [], ...over };
}

describe('AA-8 / API3-7: the self-link counts show a sweep', () => {
  test('texts_page_self_link_rows_name_the_clinic_and_the_find_count', async () => {
    operatorServer({ ...CANCELLED, 'GET /api/v1/admin/texts/phone-status': () => json(200, status({ self_links: [
      { sender_member_id: SENDER, clinic_member_id: CLINIC_ID, india_day: '2026-12-03', self_links: 4, found: 3 }] })) });
    renderAt('/operator/texts');
    const table = await screen.findByRole('table', { name: /Links patients asked for/ });
    const [row] = within(table).getAllByRole('row').slice(1);
    expect(within(row!).getByRole('link', { name: CLINIC_ID })).toHaveAttribute('href', `/operator/members/${CLINIC_ID}`);
    expect(within(table).getByRole('columnheader', { name: 'Through "find" (a phone and a reference)' })).toBeInTheDocument();
    expect(row).toHaveTextContent('3');
  });

  test('texts_page_shows_find_volume_per_lab', async () => {
    operatorServer({ ...CANCELLED, 'GET /api/v1/admin/texts/phone-status': () => json(200, status({ self_link_labs: [
      { lab_member_id: LAB_ID, india_day: '2026-12-03', found: 37 }] })) });
    renderAt('/operator/texts');
    const table = await screen.findByRole('table', { name: /Links asked for through "find", per lab/ });
    const [row] = within(table).getAllByRole('row').slice(1);
    expect(within(row!).getByRole('link', { name: LAB_ID })).toHaveAttribute('href', `/operator/members/${LAB_ID}`);
    expect(row).toHaveTextContent('3 Dec 2026');
    expect(row).toHaveTextContent('37');
  });

  test('texts_page_shows_phones_swept_across_senders', async () => {
    operatorServer({ ...CANCELLED, 'GET /api/v1/admin/texts/phone-status': () => json(200, status({ self_link_phones: [
      { phone_mask: '98xxxxxx11', india_day: '2026-12-03', self_links: 9, senders: 3 }] })) });
    renderAt('/operator/texts');
    const table = await screen.findByRole('table', { name: /Phones that got more links than one sender may send/ });
    const [row] = within(table).getAllByRole('row').slice(1);
    expect(row).toHaveTextContent('98xxxxxx11');
    expect(row).toHaveTextContent('9');
    expect(row).toHaveTextContent('3');
  });

  test('texts_page_says_when_no_lab_or_phone_stands_out', async () => {
    operatorServer({ ...CANCELLED, 'GET /api/v1/admin/texts/phone-status': () => json(200, status({})) });
    renderAt('/operator/texts');
    expect(await screen.findByText('No lab\'s orders had links asked for through "find" in the last 7 days.')).toBeInTheDocument();
    expect(screen.getByText('No phone got more links than one sender may send in a day.')).toBeInTheDocument();
  });
});

describe('UX3-10: the wrong-ABHA mark reads the order back first', () => {
  const ORDER = '0a0a0a0a-0000-4000-8000-000000000009';
  const SUPPORT: Op['SupportOrder'] = { id: ORDER, short_ref: '0A0A0A0A', order_kind: 'LAB', status: 'COMPLETED',
    status_changed_at: '2026-12-03T05:00:00Z', created_at: '2026-12-02T05:00:00Z', door: 'DASHBOARD', attention: null,
    sender_member_id: SENDER, clinic_member_id: CLINIC_ID, lab_member_id: LAB_ID, critical_alert: null, sends: [], events: [] };

  function abdmMinimal(extra: Record<string, (c: never) => Response | Promise<Response>>) {
    return operatorServer({
      'GET /api/v1/admin/abdm/status': () => refusal(503, 'X', 'x'),
      ...extra,
    });
  }

  test('wrong_abha_dialog_reads_the_order_and_names_its_reference', async () => {
    const user = userEvent.setup();
    const server = abdmMinimal({ [`GET /api/v1/admin/orders/${ORDER}`]: () => json(200, SUPPORT) });
    renderAt('/operator/abdm');
    const box = (await screen.findByRole('heading', { name: "Mark an order's ABHA as another person's" })).closest('section')!;
    await user.type(within(box).getByLabelText(/^Order id/), ORDER);
    await user.selectOptions(within(box).getByLabelText(/^Reason/), 'PATIENT_REPORTED');
    await user.click(within(box).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    const dialog = await screen.findByRole('dialog', { name: "Mark this order's ABHA as wrong?" });
    expect(await within(dialog).findByText(/Order 0A0A-0A0A/)).toBeInTheDocument();
    expect(dialog).toHaveTextContent('Completed');
    expect(server.called(`GET /api/v1/admin/orders/${ORDER}`)).toHaveLength(1);
  });

  test('wrong_abha_for_an_unknown_order_never_offers_the_mark', async () => {
    const user = userEvent.setup();
    const server = abdmMinimal({ [`GET /api/v1/admin/orders/${ORDER}`]: () => refusal(404, 'ORDER_NOT_FOUND', 'No order with this id', 'order_id') });
    renderAt('/operator/abdm');
    const box = (await screen.findByRole('heading', { name: "Mark an order's ABHA as another person's" })).closest('section')!;
    await user.type(within(box).getByLabelText(/^Order id/), ORDER);
    await user.selectOptions(within(box).getByLabelText(/^Reason/), 'PATIENT_REPORTED');
    await user.click(within(box).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    expect(await within(box).findByText('No order with this id: check the order id.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(server.called(`POST /api/v1/admin/abdm/orders/${ORDER}/wrong-abha`)).toHaveLength(0);
  });
});
