import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { expectNoAxeViolations } from '../../test/axe';
import { LAB_ID, LAB_SUMMARY, operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });

const PAY_URL = `POST /api/v1/admin/billing/labs/${LAB_ID}/payments`;
const PAY1 = 'aa000000-0000-4000-8000-0000000000a1';
const PAY2 = 'aa000000-0000-4000-8000-0000000000a2';
const PAYMENT: Op['PaymentOut'] = { payment_id: PAY1, lab_id: LAB_ID, amount_paise: 117882, method: 'UPI', payment_kind: 'PAYMENT',
  received_on: '2026-12-02', reference: 'UPI-REF-77', reversal_reason: null, reverses_payment_id: null, tds_financial_year: null, tds_quarter: null };
const HOLD: Op['TdsAwaitedOut'] = { tds_awaited_id: 'tds-1', lab_id: LAB_ID, amount_paise: 2405, financial_year: '2026-27', quarter: 3,
  held_until: '2027-02-15', cancelled: false, certified_paise: 0, tds_held_paise: 2405, recorded_at: '2026-12-03T08:35:00Z' };

function lab(extra: Record<string, Handler> = {}, summary: Partial<Op['BillingSummaryOut']> = {}) {
  return operatorServer({
    [`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`]: () => json(200, { ...LAB_SUMMARY,
      ...summary } satisfies Op['BillingSummaryOut']),
    [`GET /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`]: () => json(200, { items: [] } satisfies Op['TdsAwaitedListOut']),
    'GET /api/v1/admin/billing/statements': () => json(200, { items: [] } satisfies Op['StatementsOut']),
    ...extra,
  });
}

async function paymentBox() {
  return (await screen.findByRole('heading', { name: 'Record money received' })).closest('section')!;
}

/** "Record the payment" reads the amount back in words and figures; only "Yes, record it" sends (web review r1, Y-7). */
async function recordIt(user: ReturnType<typeof userEvent.setup>, box: HTMLElement) {
  await user.click(within(box).getByRole('button', { name: 'Record the payment' }));
  await user.click(within(await screen.findByRole('dialog', { name: 'Record this money?' })).getByRole('button', { name: 'Yes, record it' }));
}

async function fillPayment(user: ReturnType<typeof userEvent.setup>, box: HTMLElement, amount: string, reference: string) {
  await user.type(within(box).getByLabelText(/^Amount in rupees/), amount);
  await user.selectOptions(within(box).getByLabelText(/^How it was paid/), 'UPI');
  await user.type(within(box).getByLabelText(/^Reference/), reference);
  await user.type(within(box).getByLabelText(/^Received on/), '2026-12-02');
}

describe('operator money in', () => {
  test('dues_by_stage_with_billing_stage_note', async () => {
    const user = userEvent.setup();
    const note = 'Past the 30-day grace period on 1 Dec 2026; new orders pause only if NON_PAYMENT suspension is switched on (it is off).';
    const server = operatorServer({
      'GET /api/v1/admin/billing/price-lists': () => json(200, { items: [] } satisfies Op['PriceListsOut']),
      'GET /api/v1/admin/billing/statements': () => json(200, { items: [] } satisfies Op['StatementsOut']),
      'GET /api/v1/admin/billing/dues': () => json(200, { items: [{ lab_id: 'lab-p', billing_stage: 'PAST_GRACE', balance_paise: 235882,
        oldest_unpaid_due_on: '2026-10-16', oldest_unpaid_statement_id: 's1', billing_stage_note: note, tds_held_paise: 2405, tds_held_until: '2027-02-15' }] } satisfies Op['DuesOut']),
    });
    renderAt('/operator/billing');
    const box = (await screen.findByRole('heading', { name: 'Money owed, by stage' })).closest('section')!;
    const row = (await within(box).findByText('lab-p')).closest('tr')!;
    expect(row).toHaveTextContent('Past the grace period');
    expect(row).toHaveTextContent(note);
    expect(row).toHaveTextContent('₹2,358.82');
    expect(row).toHaveTextContent('16 Oct 2026');
    expect(row).toHaveTextContent('₹24.05 held until 15 Feb 2027');
    await user.selectOptions(within(box).getByLabelText(/^Stage/), 'OVERDUE');
    await waitFor(() => expect(server.called('GET /api/v1/admin/billing/dues').at(-1)!.url).toBe('/api/v1/admin/billing/dues?stage=OVERDUE'));
  });

  test('amounts_typed_in_rupees_sent_as_paise', async () => {
    const user = userEvent.setup();
    const server = lab({ [PAY_URL]: () => json(201, PAYMENT) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = await paymentBox();
    await fillPayment(user, box, '1178.82', 'UPI-REF-77');
    await recordIt(user, box);
    expect(await within(box).findByTestId('payment-said')).toHaveTextContent('Recorded: ₹1,178.82, reference UPI-REF-77.');
    expect(server.called(PAY_URL)[0]!.body).toEqual({ amount_paise: 117882, method: 'UPI', reference: 'UPI-REF-77', received_on: '2026-12-02' });
  });

  test('a_rupee_amount_with_3_decimals_is_refused_before_sending', async () => {
    const user = userEvent.setup();
    const server = lab();
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = await paymentBox();
    await fillPayment(user, box, '0.295', 'UPI-REF-1');
    await user.click(within(box).getByRole('button', { name: 'Record the payment' }));
    expect(await within(box).findByText('Enter an amount in rupees with at most 2 decimals.')).toBeInTheDocument();
    expect(server.called(PAY_URL)).toHaveLength(0);
  });

  test('payment_methods_and_tds_certificate_needs_year_and_quarter', async () => {
    const user = userEvent.setup();
    const server = lab({ [PAY_URL]: () => json(201, { ...PAYMENT, method: 'TDS_DEDUCTED', tds_financial_year: '2026-27',
      tds_quarter: 3 } satisfies Op['PaymentOut']) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = await paymentBox();
    const methods = within(within(box).getByLabelText(/^How it was paid/)).getAllByRole('option').map((o) => o.getAttribute('value'));
    expect(methods).toEqual(['BANK_TRANSFER', 'UPI', 'CHEQUE', 'TDS_DEDUCTED']);   // never PROVIDER
    await user.type(within(box).getByLabelText(/^Amount in rupees/), '24.05');
    await user.selectOptions(within(box).getByLabelText(/^How it was paid/), 'TDS_DEDUCTED');
    await user.type(within(box).getByLabelText(/^Reference/), 'F16A-77');
    await user.type(within(box).getByLabelText(/^Received on/), '2026-12-02');
    await user.click(within(box).getByRole('button', { name: 'Record the payment' }));
    expect(await within(box).findByText('A TDS certificate names its financial year and quarter.')).toBeInTheDocument();
    expect(server.called(PAY_URL)).toHaveLength(0);
    await user.type(within(box).getByLabelText(/^Financial year of the TDS/), '2026-27');
    await user.selectOptions(within(box).getByLabelText(/^Quarter of the TDS/), '3');
    await recordIt(user, box);
    await waitFor(() => expect(server.called(PAY_URL)).toHaveLength(1));
    expect(server.called(PAY_URL)[0]!.body).toEqual({ amount_paise: 2405, method: 'TDS_DEDUCTED', reference: 'F16A-77',
      received_on: '2026-12-02', tds_financial_year: '2026-27', tds_quarter: 3 });
  });

  test('same_payment_again_200_says_already_recorded_as', async () => {
    const user = userEvent.setup();
    lab({ [PAY_URL]: () => json(200, PAYMENT) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = await paymentBox();
    await fillPayment(user, box, '1178.82', 'UPI-REF-77');
    await recordIt(user, box);
    expect(await within(box).findByTestId('payment-said')).toHaveTextContent(
      `Already recorded as payment ${PAY1}: ₹1,178.82 received on 2 Dec 2026, reference UPI-REF-77. Nothing was added.`);
  });

  test('abha_shaped_reference_refused_message', async () => {
    const user = userEvent.setup();
    lab({ [PAY_URL]: () => refusal(422, 'IDENTIFIER_IN_TEXT', 'Fourteen digits look like an ABHA number; never type one here', 'reference') });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = await paymentBox();
    await fillPayment(user, box, '10', '12-3456-7890-1234');
    await recordIt(user, box);
    // Said inside the read-back dialog, which stays open (web review r1, Y-7).
    expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent('This reference looks like an ABHA number, so it was not recorded.');
  });

  test('reverse_payment_with_reason_and_key', async () => {
    const user = userEvent.setup();
    const server = lab({ [PAY_URL]: () => json(201, PAYMENT),
      [`POST /api/v1/admin/billing/payments/${PAY1}/reverse`]: () => json(201, { ...PAYMENT, payment_id: PAY2, payment_kind: 'REVERSAL',
        amount_paise: -117882, reversal_reason: 'BOUNCED', reverses_payment_id: PAY1 } satisfies Op['PaymentOut']) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = await paymentBox();
    await fillPayment(user, box, '1178.82', 'UPI-REF-77');
    await recordIt(user, box);
    await within(box).findByTestId('payment-said');
    expect(within(box).getByLabelText(/^Payment id/)).toHaveValue(PAY1);   // the payment just recorded
    await user.selectOptions(within(box).getByLabelText(/^Why/), 'BOUNCED');
    await user.click(within(box).getByRole('button', { name: 'Reverse the payment' }));
    const dialog = screen.getByRole('dialog', { name: 'Reverse this payment?' });
    expect(server.called(`POST /api/v1/admin/billing/payments/${PAY1}/reverse`)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Reverse the payment' }));
    expect(await within(box).findByText('Reversed: ₹1,178.82 is owed again.')).toBeInTheDocument();
    const call = server.called(`POST /api/v1/admin/billing/payments/${PAY1}/reverse`)[0]!;
    expect(call.body).toEqual({ reason: 'BOUNCED' });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('tds_awaited_create_list_cancel', async () => {
    const user = userEvent.setup();
    let holds: Array<typeof HOLD> = [];
    const server = lab({
      [`GET /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`]: () => json(200,
        { items: holds } satisfies Op['TdsAwaitedListOut']),
      [`POST /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`]: () => { holds = [HOLD]; return json(201, HOLD); },
      'POST /api/v1/admin/billing/tds-awaited/tds-1/cancel': () => { holds = [{ ...HOLD, cancelled: true, tds_held_paise: 0 }];
        return json(201, holds[0]); },
    });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = (await screen.findByRole('heading', { name: 'TDS deducted, certificate awaited' })).closest('section')!;
    expect(await within(box).findByText('No TDS hold.')).toBeInTheDocument();
    await user.type(within(box).getByLabelText(/^Amount in rupees/), '24.05');
    await user.type(within(box).getByLabelText(/^Financial year of the TDS/), '2026-27');
    await user.selectOptions(within(box).getByLabelText(/^Quarter of the TDS/), '3');
    await user.click(within(box).getByRole('button', { name: 'Record TDS awaited' }));
    const create = await waitFor(() => server.called(`POST /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`)[0]!);
    expect(create.body).toEqual({ amount_paise: 2405, financial_year: '2026-27', quarter: 3 });
    expect(create.headers.get('Idempotency-Key')).toBeTruthy();
    const row = (await within(box).findByText('2026-27')).closest('tr')!;
    expect(row).toHaveTextContent(/Q3₹24\.05₹24\.0515 Feb 2027Holding/);
    await user.click(within(row).getByRole('button', { name: 'Cancel the hold for 2026-27 Q3' }));
    await user.click(within(screen.getByRole('dialog', { name: 'Cancel this TDS hold?' })).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(within(box).getByText('Cancelled')).toBeInTheDocument());
    expect(server.called('POST /api/v1/admin/billing/tds-awaited/tds-1/cancel')[0]!.headers.get('Idempotency-Key')).toBeTruthy();
  });

  test('tds_held_shown_in_summary', async () => {
    lab({}, { tds_held_paise: 2405, tds_held_until: '2027-02-15', credit_explanation: 'A credit of ₹10.00 is used first on the next invoice.' });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    expect(await screen.findByTestId('tds-held')).toHaveTextContent('₹24.05 held until 15 Feb 2027');
    expect(screen.getByTestId('lab-summary')).toHaveTextContent('₹1,178.82');
    expect(screen.getByText('A credit of ₹10.00 is used first on the next invoice.')).toBeInTheDocument();
  });

  test('lab_billing_is_axe_clean', async () => {
    lab({ [`GET /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`]: () => json(200,
      { items: [HOLD] } satisfies Op['TdsAwaitedListOut']) });
    const { container } = renderAt(`/operator/billing/labs/${LAB_ID}`);
    await screen.findByTestId('lab-summary');
    await screen.findByText('2026-27');
    await expectNoAxeViolations(container);
  });
});
