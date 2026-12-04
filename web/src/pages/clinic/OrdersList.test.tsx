import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Attention, Schemas } from '../../api/types';
import { ATTENTION_TEXT } from '../../text/attention';
import { expectNoAxeViolations } from '../../test/axe';
import { DOCTOR_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, type Seen } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

function order(i: number, over: Partial<Schemas['OrderSummary']> = {}): Schemas['OrderSummary'] {
  return { id: `0d000000-0000-4000-8000-${String(i).padStart(12, '0')}`, short_ref: `ABCD${String(1000 + i)}`,
    patient_name: `Patient ${i}`, doctor: { id: 'd1', full_name: 'Dr. Asha Rao' }, lab: { id: 'l1', name: 'City Lab' },
    status: 'SENT', status_changed_at: '2026-12-03T08:35:00Z', created_at: '2026-12-03T08:35:00Z', urgency: 'ROUTINE',
    attention: null, critical_unacknowledged: false, choice_mode: 'PATIENT_CHOSE_IN_CLINIC', chosen_by: 'PATIENT',
    clinic_id: 'c1', order_kind: 'LAB', ...over };
}

function setup(items: Schemas['OrderSummary'][], opts: { total?: number; critical?: number } = {}) {
  storeSession({ membershipId: DOCTOR_M.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
    'GET /api/v1/orders': (c: Seen) => {
      const q = new URL(c.url, 'http://x').searchParams;
      if (q.get('critical') === 'true' && q.get('limit') === '1') {
        return json(200, { items: [], total: opts.critical ?? 0, limit: 1, offset: 0 } satisfies Schemas['OrderPage']);
      }
      return json(200, { items, total: opts.total ?? items.length, limit: 50,
        offset: Number(q.get('offset') ?? 0) } satisfies Schemas['OrderPage']);
    },
  });
}

const listCalls = (s: ReturnType<typeof setup>) => s.called('GET /api/v1/orders')
  .filter((c) => !c.url.includes('limit=1&') && !c.url.endsWith('limit=1'));

describe('orders list', () => {
  test('rows_show_ref_patient_doctor_status_urgency_lab_created_ist', async () => {
    setup([order(1, { urgency: 'URGENT' })]);
    renderAt('/orders');
    const row = (await screen.findByText('Patient 1')).closest('tr')!;
    const cells = within(row);
    expect(cells.getByText('ABCD-1001')).toBeInTheDocument();
    expect(cells.getByText('Dr. Asha Rao')).toBeInTheDocument();
    expect(cells.getByText('Sent to the lab')).toBeInTheDocument();
    expect(cells.getByText('Urgent')).toBeInTheDocument();
    expect(row.querySelector('.badge.tone-warning svg')).not.toBeNull();   // urgency has its icon
    expect(cells.getByText('City Lab')).toBeInTheDocument();
    expect(cells.getByText('3 Dec 2026, 14:05 IST')).toBeInTheDocument();
    expect(cells.getByRole('link', { name: /ABCD-1001/ })).toHaveAttribute('href', `/orders/${order(1).id}`);
  });

  test('critical_rows_have_icon_and_words_not_colour', async () => {
    setup([order(1, { critical_unacknowledged: true, attention: 'CRITICAL_RESULT' })]);
    renderAt('/orders');
    const row = (await screen.findByText('Patient 1')).closest('tr')!;
    const mark = within(row).getByText('Critical result not acknowledged');
    expect(mark.closest('.badge')?.querySelector('svg')).not.toBeNull();
  });

  test('critical_count_shown_on_open', async () => {
    const server = setup([order(1)], { critical: 3 });
    renderAt('/orders');
    // Web review r2 (UX2-20): a visible box, not a second live region (the shell's banner announces the count).
    const heading = await screen.findByRole('heading', { name: /3 orders have a critical result nobody has acknowledged/ });
    expect(heading.closest('.critical-count')).not.toBeNull();
    expect(heading.closest('[role="alert"]')).toBeNull();
    expect(server.called('GET /api/v1/orders').filter((c) => c.url === '/api/v1/orders?critical=true&limit=1'))
      .toHaveLength(1);
  });

  test('no_critical_alert_when_none', async () => {
    setup([order(1)], { critical: 0 });
    renderAt('/orders');
    await screen.findByText('Patient 1');
    expect(document.querySelector('.critical-count')).toBeNull();
  });

  test('attention_text_for_every_reason', async () => {
    const reasons = Object.keys(ATTENTION_TEXT) as Attention[];
    setup(reasons.map((a, i) => order(i + 1, { attention: a })));
    renderAt('/orders');
    await screen.findByText('Patient 1');
    for (const a of reasons) expect(screen.getByText(ATTENTION_TEXT[a])).toBeInTheDocument();
  });

  test('critical_filter_uses_the_api_parameter', async () => {
    const user = userEvent.setup();
    const server = setup([order(1)]);
    renderAt('/orders');
    await screen.findByText('Patient 1');
    await user.click(screen.getByLabelText('Only orders with an unacknowledged critical result'));
    await waitFor(() => expect(server.calls.some((c) => c.url === '/api/v1/orders?critical=true&limit=50&offset=0'))
      .toBe(true));
  });

  test('fetches_on_open_and_refresh_only', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const server = setup([order(1)]);
    renderAt('/orders');
    await screen.findByText('Patient 1');
    expect(listCalls(server)).toHaveLength(1);
    await act(async () => { vi.advanceTimersByTime(10 * 60_000); window.dispatchEvent(new Event('focus')); });
    expect(listCalls(server)).toHaveLength(1);
    vi.useRealTimers();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(listCalls(server)).toHaveLength(2));
  });

  test('shows_total_and_pages', async () => {
    const user = userEvent.setup();
    const server = setup(Array.from({ length: 50 }, (_, i) => order(i + 1)), { total: 120 });
    renderAt('/orders');
    expect(await screen.findByText('120 orders · page 1 of 3')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    await waitFor(() => expect(server.calls.some((c) => c.url === '/api/v1/orders?limit=50&offset=50')).toBe(true));
    expect(await screen.findByText('120 orders · page 2 of 3')).toBeInTheDocument();
  });

  test('empty_list_text_and_new_order_button', async () => {
    setup([]);
    renderAt('/orders');
    expect(await screen.findByText('No orders yet.')).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: 'New order' }).some((l) => l.getAttribute('href') === '/orders/new'))
      .toBe(true);
  });

  test('orders_list_is_axe_clean', async () => {
    setup([order(1, { critical_unacknowledged: true, attention: 'CRITICAL_RESULT', urgency: 'URGENT' }), order(2)],
      { critical: 1 });
    const { container } = renderAt('/orders');
    await screen.findByText('Patient 2');
    await expectNoAxeViolations(container);
  });
});
