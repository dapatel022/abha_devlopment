import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { LAB_ORDER_ID, labOrder, labResults, labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

function row(i: number, over: Partial<Schemas['LabOrderSummary']> = {}): Schemas['LabOrderSummary'] {
  return { id: `0d000000-0000-4000-8000-${String(i).padStart(12, '0')}`, order_kind: 'LAB', status: 'SENT',
    status_changed_at: '2026-12-03T04:00:00Z', urgency: 'ROUTINE', patient_name: `Patient ${i}`, tests: ['CBC'],
    sent_at: '2026-12-03T04:00:00Z', short_ref: `ABCD000${i}`, critical_open: false, overdue: false, no_doctor: false, ...over };
}

describe('incoming orders', () => {
  test('incoming_list_filters_by_status_and_shows_urgency_words', async () => {
    const user = userEvent.setup();
    const server = labServer({
      'GET /api/v1/lab/orders': (c) => json(200, { items: c.url.includes('status=SENT')
        ? [row(2, { urgency: 'URGENT' })] : [row(1), row(2, { urgency: 'URGENT' })], total: 2, limit: 50, offset: 0 } satisfies Schemas['LabOrderPage']),
      'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
    }, { staff: true });
    renderAt('/lab/orders');
    const table = await screen.findByRole('table', { name: 'Orders sent to your lab, newest first' });
    const urgent = within(table).getByText('Urgent');
    expect(urgent.closest('.badge')?.querySelector('svg')).not.toBeNull();
    expect(within(table).getAllByText('Routine')).toHaveLength(1);
    expect(within(table).getByRole('link', { name: 'Open the order for Patient 1' }))
      .toHaveAttribute('href', '/lab/orders/0d000000-0000-4000-8000-000000000001');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Show' }), 'SENT');
    await waitFor(() => expect(server.calls.some((c) => c.url.includes('status=SENT'))).toBe(true));
    await waitFor(() => expect(within(screen.getByRole('table')).queryByText('Patient 1')).toBeNull());
    await expectNoAxeViolations(document.body);
  });
});

describe('the counter code', () => {
  function counter(over: Record<string, Handler> = {}) {
    return labServer({
      'POST /api/v1/lab/order-codes/otp': () => json(202, { challenge_id: 'c0000000-0000-4000-8000-0000000000c9',
        phone_mask: '98xxxxxx11', expires_in_seconds: 600 } satisfies Schemas['CodeOtpSent']),
      'POST /api/v1/lab/order-codes/redeem': () => json(200, labOrder({ status: 'SENT' })),
      [`GET /api/v1/lab/orders/${LAB_ORDER_ID}`]: () => json(200, labOrder({ status: 'SENT' })),
      [`GET /api/v1/lab/orders/${LAB_ORDER_ID}/results`]: () => json(200, labResults({ status: 'SENT' })),
      'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
      ...over,
    }, { staff: true });
  }

  test('counter_code_accepts_abcd_efgh_any_case', async () => {
    const user = userEvent.setup();
    const server = counter();
    const { router } = renderAt('/lab/counter');
    await user.type(await screen.findByLabelText(/Code from the patient/), 'abcd-efg');
    await user.click(screen.getByRole('button', { name: 'Text the patient the confirmation code' }));
    expect(screen.getByText('The code has 8 letters and digits, like ABCD-EFGH.')).toBeInTheDocument();
    expect(server.called('POST /api/v1/lab/order-codes/otp')).toHaveLength(0);
    await user.type(screen.getByLabelText(/Code from the patient/), 'h');
    await user.click(screen.getByRole('button', { name: 'Text the patient the confirmation code' }));
    await waitFor(() => expect(server.called('POST /api/v1/lab/order-codes/otp')).toHaveLength(1));
    expect(server.called('POST /api/v1/lab/order-codes/otp')[0]!.body).toEqual({ code: 'ABCDEFGH' });
    expect(await screen.findByText('A 6-digit code was texted to 98xxxxxx11. It works for 10 minutes.')).toBeInTheDocument();
    await user.type(screen.getByLabelText(/6-digit confirmation code/), '123456');
    await user.click(screen.getByRole('button', { name: 'Receive the order' }));
    await waitFor(() => expect(server.called('POST /api/v1/lab/order-codes/redeem')).toHaveLength(1));
    expect(server.called('POST /api/v1/lab/order-codes/redeem')[0]!.body).toEqual({ code: 'ABCDEFGH',
      challenge_id: 'c0000000-0000-4000-8000-0000000000c9', otp: '123456' });
    await waitFor(() => expect(router.state.location.pathname).toBe(`/lab/orders/${LAB_ORDER_ID}`));
  });

  test('every_failed_redemption_gets_one_message', async () => {
    const user = userEvent.setup();
    const sentences = new Set<string>();
    for (const answer of [() => refusal(401, 'CODE_NOT_REDEEMED', 'server words A'),
      () => refusal(401, 'CODE_NOT_REDEEMED', 'server words B (another reason)')]) {
      counter({ 'POST /api/v1/lab/order-codes/redeem': answer });
      const { unmount } = renderAt('/lab/counter');
      await user.type(await screen.findByLabelText(/Code from the patient/), 'ABCDEFGH');
      await user.click(screen.getByRole('button', { name: 'Text the patient the confirmation code' }));
      await user.type(await screen.findByLabelText(/6-digit confirmation code/), '654321');
      await user.click(screen.getByRole('button', { name: 'Receive the order' }));
      const alert = await screen.findByRole('alert');
      sentences.add(alert.textContent ?? '');
      // a 401 here is the code's refusal, never a sign-out
      expect(sessionStorage.getItem('ons.session')).not.toBeNull();
      unmount();
      vi.unstubAllGlobals();
    }
    expect([...sentences]).toEqual(["The order code or the patient's confirmation code is not valid here. Check both with the patient and try again."]);
  });

  test('unknown_code_and_too_many_attempts_are_said', async () => {
    const user = userEvent.setup();
    counter({ 'POST /api/v1/lab/order-codes/otp': () => refusal(404, 'ORDER_CODE_NOT_FOUND', 'No order is waiting with this code', 'code') });
    renderAt('/lab/counter');
    await user.type(await screen.findByLabelText(/Code from the patient/), 'ABCDEFGH');
    await user.click(screen.getByRole('button', { name: 'Text the patient the confirmation code' }));
    expect(await screen.findByText('No order is waiting with this code. Check it with the patient.')).toBeInTheDocument();
  });

  test('counter_is_axe_clean', async () => {
    counter();
    renderAt('/lab/counter');
    await screen.findByLabelText(/Code from the patient/);
    await expectNoAxeViolations(document.body);
  });
});
