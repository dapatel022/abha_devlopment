/**
 * Web review round 3 — the lab's list and prices (ruling AA-9; API3-2, API3-4 with surviving mutant R3-M4).
 */
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

function row(i: number, over: Partial<Schemas['LabOrderSummary']> = {}): Schemas['LabOrderSummary'] {
  return { id: `0d000000-0000-4000-8000-${String(i).padStart(12, '0')}`, order_kind: 'LAB', status: 'REPORT_READY',
    status_changed_at: '2026-12-03T04:00:00Z', urgency: 'ROUTINE', patient_name: `Patient ${i}`, tests: ['CBC'],
    sent_at: '2026-12-03T04:00:00Z', short_ref: `ABCD000${i}`, critical_open: false, overdue: false, no_doctor: false, ...over };
}

describe('API3-4: a new filter starts on its first page', () => {
  test('a_banner_link_from_page_3_asks_the_first_page_of_the_filter', async () => {
    const user = userEvent.setup();
    const server = labServer({
      'GET /api/v1/lab/orders': (c) => {
        const q = new URL(c.url, 'http://x').searchParams;
        const offset = Number(q.get('offset') ?? '0');
        const critical = q.get('critical') === 'true';
        const total = critical ? 2 : 160;
        const items = offset < total ? Array.from({ length: Math.min(50, total - offset) }, (_, i) => row(offset + i + 1,
          { critical_open: critical })) : [];
        return json(200, { items, total, limit: 50, offset } satisfies Schemas['LabOrderPage']);
      },
      'GET /api/v1/lab/orders/alert-counts': () => json(200, { critical_open: 2, new_orders: 0, overdue: 0 } satisfies Schemas['LabAlertCounts']),
    }, { staff: true });
    renderAt('/lab/orders');
    await screen.findByText('Patient 1');
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    await screen.findByText('Patient 51');
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    await screen.findByText('Patient 101');
    await user.click(await screen.findByRole('link', { name: 'Show the orders with an open critical result' }));
    await screen.findByText('Patient 2');
    const critical = server.calls.filter((c) => c.path === '/api/v1/lab/orders' && c.url.includes('critical=true'));
    // kills R3-M4 (and the offset kept across a filter change): never a read of the old page under the new filter
    expect(critical.map((c) => new URL(c.url, 'http://x').searchParams.get('offset'))).toEqual(['0']);
  });
});

describe('API3-2: a withdrawn offer\'s old code is never sent back', () => {
  function offer(over: Partial<Schemas['LabTestOut']> = {}): Schemas['LabTestOut'] {
    return { code: 'CBC', name: 'Complete blood count', price_paise: 30000, price_rupees: '300.00', lab_code: 'C1',
      active: false, test_retired: false, updated_at: '2026-12-03T04:00:00Z', is_panel: true, specimen: 'WHOLE_BLOOD', ...over };
  }
  const catalogue = (codes: string[]) => ({ items: codes.map((code) => ({ id: `t-${code}`, code, name: code, components: [],
    is_panel: false, loinc_code: null, retired: false, specimen: 'WHOLE_BLOOD' as const, family_rule: 'ALLOWED' as const })),
  total: codes.length });

  test('reoffering_a_withdrawn_test_does_not_send_its_old_code', async () => {
    const user = userEvent.setup();
    const server = labServer({
      'GET /api/v1/members/me/tests': () => json(200, { items: [offer()], total: 1 } satisfies Schemas['LabTestPage']),
      'GET /api/v1/catalogue/tests': () => json(200, catalogue(['CBC']) satisfies Schemas['CataloguePage']),
      'PUT /api/v1/members/me/tests/CBC': () => json(200, offer({ active: true, lab_code: null })),
    });
    renderAt('/lab/tests');
    const input = await screen.findByLabelText('New price for Complete blood count (₹)');
    await user.clear(input);
    await user.type(input, '320');
    await user.click(screen.getByRole('button', { name: 'Save the price of Complete blood count' }));
    await waitFor(() => expect(server.called('PUT /api/v1/members/me/tests/CBC')).toHaveLength(1));
    expect(server.called('PUT /api/v1/members/me/tests/CBC')[0]!.body).toEqual({ price_paise: 32000 });
  });

  test('a_bulk_line_without_a_code_never_brings_back_a_withdrawn_offers_code', async () => {
    const user = userEvent.setup();
    const server = labServer({
      'GET /api/v1/members/me/tests': () => json(200, { items: [offer()], total: 1 } satisfies Schemas['LabTestPage']),
      'GET /api/v1/catalogue/tests': () => json(200, catalogue(['CBC']) satisfies Schemas['CataloguePage']),
      'POST /api/v1/members/me/tests/bulk': () => json(200, { created: 0, updated: 0, withdrawn: 0, unchanged: 0, reinstated: 1,
        items: [] } satisfies Schemas['LabTestBulkResult']),
    });
    renderAt('/lab/tests');
    await user.type(await screen.findByLabelText(/Price lines/), 'CBC,450');
    await user.click(screen.getByRole('button', { name: 'Save all these prices' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/tests/bulk')).toHaveLength(1));
    expect(server.called('POST /api/v1/members/me/tests/bulk')[0]!.body).toEqual({ items: [{ code: 'CBC', price_paise: 45000 }],
      withdraw_missing: false });
  });

  test('a_bulk_line_does_not_keep_a_code_another_line_takes', async () => {
    const user = userEvent.setup();
    const server = labServer({
      'GET /api/v1/members/me/tests': () => json(200, { items: [offer({ code: 'A', name: 'A', active: true, lab_code: 'C1' })],
        total: 1 } satisfies Schemas['LabTestPage']),
      'GET /api/v1/catalogue/tests': () => json(200, catalogue(['A', 'B']) satisfies Schemas['CataloguePage']),
      'POST /api/v1/members/me/tests/bulk': () => json(200, { created: 1, updated: 1, withdrawn: 0, unchanged: 0, reinstated: 0,
        items: [] } satisfies Schemas['LabTestBulkResult']),
    });
    renderAt('/lab/tests');
    await user.type(await screen.findByLabelText(/Price lines/), 'A,100{Enter}B,200,C1');
    await user.click(screen.getByRole('button', { name: 'Save all these prices' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/tests/bulk')).toHaveLength(1));
    expect(server.called('POST /api/v1/members/me/tests/bulk')[0]!.body).toEqual({ items: [
      { code: 'A', price_paise: 10000 }, { code: 'B', price_paise: 20000, lab_code: 'C1' }], withdraw_missing: false });
  });
});
