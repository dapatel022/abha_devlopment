/**
 * Web review round 2 — the lab's list, prices, counter and location (rulings Z-5, Z-11, Z-15; UX2-6, UX2-19, UX2-20,
 * API2-5, API2-13, API2-16, API2-20).
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

function row(i: number, over: Partial<Schemas['LabOrderSummary']> = {}): Schemas['LabOrderSummary'] {
  return { id: `0d000000-0000-4000-8000-${String(i).padStart(12, '0')}`, order_kind: 'LAB', status: 'REPORT_READY',
    status_changed_at: '2026-12-03T04:00:00Z', urgency: 'ROUTINE', patient_name: `Patient ${i}`, tests: ['CBC'],
    sent_at: '2026-12-03T04:00:00Z', short_ref: `ABCD000${i}`, critical_open: false, overdue: false, no_doctor: false, ...over };
}
function page(items: Schemas['LabOrderSummary'][], total = items.length, offset = 0): Schemas['LabOrderPage'] {
  return { items, total, limit: 50, offset };
}

describe('the lab list (Z-5)', () => {
  test('lab_list_marks_critical_and_overdue_rows', async () => {
    labServer({ 'GET /api/v1/lab/orders': () => json(200, page([row(1, { critical_open: true }), row(2, { overdue: true }),
      row(3, { no_doctor: true }), row(4)])) }, { staff: true });
    renderAt('/lab/orders');
    const table = await screen.findByRole('table');
    const critical = within(table).getByText('Patient 1').closest('tr')!;
    expect(critical).toHaveClass('row-critical');
    const badge = within(critical).getByText('Critical result not acknowledged');
    expect(badge.closest('.badge')?.querySelector('svg')).not.toBeNull();          // icon + words, not colour only
    expect(within(within(table).getByText('Patient 2').closest('tr')!).getByText('Overdue')).toBeInTheDocument();
    expect(within(within(table).getByText('Patient 3').closest('tr')!).getByText('No doctor — phone the patient')).toBeInTheDocument();
    const plain = within(table).getByText('Patient 4').closest('tr')!;
    expect(plain).not.toHaveClass('row-critical');
    expect(within(plain).queryByText(/Critical|Overdue|No doctor/)).toBeNull();
    // the reference column: a clinic phoning about "ABCD-0004" can be found
    expect(within(plain).getByText('ABCD-0004')).toBeInTheDocument();
  });

  test('critical_filter_from_the_address_asks_the_api_for_critical_only', async () => {
    const server = labServer({ 'GET /api/v1/lab/orders': (c) => json(200, page(c.url.includes('critical=true')
      ? [row(1, { critical_open: true })] : [row(1, { critical_open: true }), row(2)])) }, { staff: true });
    renderAt('/lab/orders?critical=1');
    const table = await screen.findByRole('table');
    expect(within(table).queryByText('Patient 2')).toBeNull();
    expect(server.calls.filter((c) => c.path === '/api/v1/lab/orders').every((c) => c.url.includes('critical=true'))).toBe(true);
    expect(screen.getByRole('combobox', { name: 'Show' })).toHaveValue('critical');
  });

  test('overdue_and_new_filters_from_the_address', async () => {
    const server = labServer({ 'GET /api/v1/lab/orders': () => json(200, page([row(1)])) }, { staff: true });
    const first = renderAt('/lab/orders?overdue=1');
    await screen.findByRole('table');
    expect(server.calls.some((c) => c.url.includes('overdue=true'))).toBe(true);
    first.unmount();
    vi.unstubAllGlobals();
    const second = labServer({ 'GET /api/v1/lab/orders': () => json(200, page([row(1, { status: 'SENT' })])) }, { staff: true });
    renderAt('/lab/orders?status=SENT');
    await screen.findByRole('table');
    expect(second.calls.some((c) => c.url.includes('status=SENT'))).toBe(true);
  });

  test('cancelled_orders_can_be_listed', async () => {
    labServer({ 'GET /api/v1/lab/orders': () => json(200, page([row(1)])) }, { staff: true });
    renderAt('/lab/orders');
    const select = await screen.findByRole('combobox', { name: 'Show' });
    expect(within(select).getByRole('option', { name: 'Cancelled' })).toBeInTheDocument();
  });

  test('refresh_past_the_end_returns_to_the_last_page_and_next_stops_at_the_cap', async () => {
    const user = userEvent.setup();
    let total = 60;
    const server = labServer({ 'GET /api/v1/lab/orders': (c) => {
      const offset = Number(new URL(c.url, 'http://x').searchParams.get('offset') ?? '0');
      const items = offset < total ? Array.from({ length: Math.min(50, total - offset) }, (_, i) => row(offset + i + 1)) : [];
      return json(200, page(items, total, offset));
    } }, { staff: true });
    renderAt('/lab/orders');
    await screen.findByText('Patient 1');
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    await screen.findByText('Patient 51');
    total = 40;
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    // kills: "No orders" with no pager when the page lies past the end
    expect(await screen.findByText('Patient 1')).toBeInTheDocument();
    expect(server.calls.filter((c) => c.path === '/api/v1/lab/orders').at(-1)!.url).toContain('offset=0');
  });
});

describe('prices (Z-11)', () => {
  function offer(over: Partial<Schemas['LabTestOut']> = {}): Schemas['LabTestOut'] {
    return { code: 'HBA1C', name: 'HbA1c', price_paise: 45000, price_rupees: '450.00', lab_code: 'HBA-01', active: true,
      test_retired: false, updated_at: '2026-12-03T04:00:00Z', is_panel: false, specimen: 'WHOLE_BLOOD', ...over };
  }

  test('changing_a_price_keeps_the_labs_own_code', async () => {
    const user = userEvent.setup();
    let current = offer();
    const server = labServer({
      'GET /api/v1/members/me/tests': () => json(200, { items: [current], total: 1 } satisfies Schemas['LabTestPage']),
      'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
      'PUT /api/v1/members/me/tests/HBA1C': () => { current = offer({ price_paise: 48000, price_rupees: '480.00',
        updated_at: '2026-12-03T05:00:00Z' }); return json(200, current); },
    });
    renderAt('/lab/tests');
    const input = await screen.findByLabelText('New price for HbA1c (₹)');
    await user.clear(input);
    await user.type(input, '480');
    await user.click(screen.getByRole('button', { name: 'Save the price of HbA1c' }));
    await waitFor(() => expect(server.called('PUT /api/v1/members/me/tests/HBA1C')).toHaveLength(1));
    // PUT is a replace: a missing lab_code would erase the lab's own code
    expect(server.called('PUT /api/v1/members/me/tests/HBA1C')[0]!.body).toEqual({ price_paise: 48000, lab_code: 'HBA-01' });
    // UX2-19: the row says it was saved, after the list is read again
    expect(await screen.findByText('Saved: HbA1c at ₹480.00.')).toBeInTheDocument();
  });

  test('a_bulk_line_without_an_own_code_keeps_the_stored_code', async () => {
    const user = userEvent.setup();
    const server = labServer({
      'GET /api/v1/members/me/tests': () => json(200, { items: [offer()], total: 1 } satisfies Schemas['LabTestPage']),
      'GET /api/v1/catalogue/tests': () => json(200, { items: [{ id: 't-HBA1C', code: 'HBA1C', name: 'HbA1c', components: [],
        is_panel: false, loinc_code: null, retired: false, specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' }], total: 1 } satisfies Schemas['CataloguePage']),
      'POST /api/v1/members/me/tests/bulk': () => json(200, { created: 0, updated: 1, withdrawn: 0, unchanged: 0, reinstated: 0, items: [] } satisfies Schemas['LabTestBulkResult']),
    });
    renderAt('/lab/tests');
    const box = await screen.findByLabelText(/Price lines/);
    expect(box).toHaveAccessibleDescription(/A line without your own code keeps the code already stored/);
    await user.type(box, 'HBA1C,480');
    await user.click(screen.getByRole('button', { name: 'Save all these prices' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/tests/bulk')).toHaveLength(1));
    expect(server.called('POST /api/v1/members/me/tests/bulk')[0]!.body).toMatchObject({
      items: [{ code: 'HBA1C', price_paise: 48000, lab_code: 'HBA-01' }] });
  });
});

describe('the counter (API2-16)', () => {
  test('a_lost_answer_on_redeem_says_could_not_confirm_and_points_to_the_orders', async () => {
    const user = userEvent.setup();
    labServer({
      'POST /api/v1/lab/order-codes/otp': () => json(200, { challenge_id: 'c0000000-0000-4000-8000-000000000001',
        phone_mask: '98xxxxxx11', expires_in_seconds: 600 } satisfies Schemas['CodeOtpSent']),
      'POST /api/v1/lab/order-codes/redeem': () => json(503, { detail: { code: 'UNAVAILABLE', message: 'x', field: null } }),
    }, { staff: true });
    renderAt('/lab/counter');
    await user.type(await screen.findByLabelText(/Code from the patient/), 'abcd-efgh');
    await user.click(screen.getByRole('button', { name: 'Text the patient the confirmation code' }));
    await user.type(await screen.findByLabelText(/6-digit confirmation code/), '123456');
    await user.click(screen.getByRole('button', { name: 'Receive the order' }));
    expect(await screen.findByText(/We could not confirm whether the order reached your lab/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open your incoming orders' })).toHaveAttribute('href', '/lab/orders');
    expect(screen.queryByText(/not valid here/)).toBeNull();
  });
});
