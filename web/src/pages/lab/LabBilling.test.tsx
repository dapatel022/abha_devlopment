import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { LSTAFF_M, me, storeSession } from '../../test/people';
import { labServer, LAB_MEMBER_ID } from '../../test/lab';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const ST_ID = '5a000000-0000-4000-8000-000000000051';
const SUMMARY_ROW: Schemas['StatementSummaryOut'] = { statement_id: ST_ID, lab_id: LAB_MEMBER_ID, billing_month: '2026-11',
  document_kind: 'TAX_INVOICE', invoice_no: 'ONN/26-27/0007', issued_on: '2026-12-01', due_on: '2026-12-16', total_paise: 117882 };
const ZERO_ROW: Schemas['StatementSummaryOut'] = { ...SUMMARY_ROW, statement_id: '5a000000-0000-4000-8000-000000000052',
  billing_month: '2026-10', document_kind: 'STATEMENT', invoice_no: null, due_on: null, total_paise: 0 };
const STATEMENT: Schemas['StatementOut'] = { ...SUMMARY_ROW, billing_plan: 'STANDARD', price_list_version: 2, trial: false,
  reverse_charge: false, sac_code: '998319', place_of_supply_state: 'KA', place_of_supply_code: '29',
  supplier: { name: 'Order Network – TEST ONLY', address: '1 Test Road', gstin: '29AAACN1234Q1Z6', state: 'KA' },
  recipient: { name: 'City Lab', address: '5 Hill Road', gstin: '29ABCDE1234F1Z5', state: 'KA' },
  lines: [{ item: 'PLAN_MONTHLY', description: 'Standard plan, November 2026', quantity: 1, unit_paise: 99900, amount_paise: 99900 },
    { item: 'ORDER_COMPLETED', description: 'Orders completed in November', quantity: 12, unit_paise: 0, amount_paise: 0 }],
  taxable_paise: 99900, cgst_rate_bp: 900, cgst_paise: 8991, sgst_rate_bp: 900, sgst_paise: 8991, igst_rate_bp: 0,
  igst_paise: 0, total_paise: 117882,
  credit_notes: [{ credit_note_no: 'ONN/CN/26-27/0001', credit_note_kind: 'WAIVER', issued_on: '2026-12-02',
    taxable_paise: 8475, cgst_paise: 763, sgst_paise: 762, igst_paise: 0, round_off_paise: 37, total_paise: 10037 }] };

function summary(over: Partial<Schemas['BillingSummaryOut']> = {}): Schemas['BillingSummaryOut'] {
  return { billing_plan: 'STANDARD', trial_until: null, price_list_version: 2, plan_monthly_paise: 99900, order_fee_paise: 0,
    next_billing_plan: 'API', next_billing_plan_from: '2027-01', balance_paise: 117882, billing_stage: 'OVERDUE',
    oldest_unpaid_due_on: '2026-12-16', gstin: '29ABCDE1234F1Z5', place_of_supply_state: 'KA', prices_before_gst: true,
    gst_rate_bp: 1800, next_price_list_version: 3, next_price_list_from: '2027-04', next_plan_monthly_paise: 149900,
    credit_explanation: null, tds_held_paise: 0, tds_held_until: null, ...over };
}

function setup(over: Record<string, Handler> = {}) {
  return labServer({
    'GET /api/v1/lab/billing/summary': () => json(200, summary()),
    'GET /api/v1/lab/billing/statements': () => json(200, { items: [SUMMARY_ROW, ZERO_ROW] } satisfies Schemas['StatementsOut']),
    [`GET /api/v1/lab/billing/statements/${ST_ID}`]: () => json(200, STATEMENT),
    'GET /api/v1/lab/billing/payments': () => json(200, { items: [
      { payment_id: 'p1', lab_id: LAB_MEMBER_ID, payment_kind: 'PAYMENT', amount_paise: 50000, method: 'TDS_DEDUCTED',
        reference: 'TDS-Q3', received_on: '2026-12-05', tds_financial_year: '2026-27', tds_quarter: 3 },
      { payment_id: 'p2', lab_id: LAB_MEMBER_ID, payment_kind: 'REVERSAL', amount_paise: -20000, method: 'CHEQUE',
        reference: 'CHQ-1', received_on: '2026-12-06', reversal_reason: 'BOUNCED', reverses_payment_id: 'p0' }] } satisfies Schemas['LabPaymentsOut']),
    'GET /api/v1/lab/billing/usage': () => json(200, { billing_month: '2026-12', usage_counts: { ORDER_COMPLETED: 7,
      API_ORDER_RECEIVED: 2 }, items: [], total: 0 } satisfies Schemas['UsageOut']),
    ...over,
  });
}

describe('lab billing', () => {
  test('summary_shows_plan_monthly_price_fee_balance_and_stage', async () => {
    setup();
    renderAt('/lab/billing');
    const s = await screen.findByTestId('billing-summary');
    expect(within(s).getByText('Standard')).toBeInTheDocument();
    expect(within(s).getByText('₹999.00')).toBeInTheDocument();
    expect(within(s).getByText('No fee per order')).toBeInTheDocument();
    expect(within(s).getByText('₹1,178.82')).toBeInTheDocument();
    expect(within(s).getByText('Owed to the network')).toBeInTheDocument();
    expect(within(s).getByText('Overdue')).toBeInTheDocument();
    expect(within(s).getByText('16 Dec 2026')).toBeInTheDocument();
  });

  test('prices_before_gst_and_gst_rate_shown', async () => {
    setup();
    renderAt('/lab/billing');
    expect(await screen.findByText('Prices are before GST. GST at 18% is added on the tax invoice.')).toBeInTheDocument();
    expect(screen.getByText('Price list version 2')).toBeInTheDocument();
  });

  test('next_price_list_and_next_plan_lines', async () => {
    setup();
    renderAt('/lab/billing');
    expect(await screen.findByText('From Jan 2027 your plan becomes API.')).toBeInTheDocument();
    expect(screen.getByText('A new price list (version 3) applies from Apr 2027.')).toBeInTheDocument();
    expect(screen.getByText('₹1,499.00')).toBeInTheDocument();
  });

  test('credit_explanation_shown', async () => {
    setup({ 'GET /api/v1/lab/billing/summary': () => json(200, summary({ balance_paise: -5000, billing_stage: 'CLEAR',
      credit_explanation: 'A SERVER SENTENCE about where the credit came from.' })) });
    renderAt('/lab/billing');
    expect(await screen.findByText('A SERVER SENTENCE about where the credit came from.')).toBeInTheDocument();
    expect(screen.getByText('In your favour (credit)')).toBeInTheDocument();
    expect(screen.getByText('₹50.00')).toBeInTheDocument();   // the amount without a minus beside "in your favour"
  });

  test('tds_held_line', async () => {
    setup({ 'GET /api/v1/lab/billing/summary': () => json(200, summary({ tds_held_paise: 11788, tds_held_until: '2027-02-15' })) });
    renderAt('/lab/billing');
    expect(await screen.findByText(/₹117.88 is tax you deducted at source \(TDS\)\. It is held .* until 15 Feb 2027/)).toBeInTheDocument();
  });

  test('statement_detail_shows_lines_tax_heads_place_of_supply_reverse_charge_no_and_credit_notes_with_round_off', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/lab/billing');
    await user.click(await screen.findByRole('button', { name: 'Show Tax invoice ONN/26-27/0007' }));
    const doc = await screen.findByTestId('statement');
    expect(server.called(`GET /api/v1/lab/billing/statements/${ST_ID}`)).toHaveLength(1);
    expect(within(doc).getByText('Plan for the month')).toBeInTheDocument();
    expect(within(doc).getByText('Standard plan, November 2026')).toBeInTheDocument();
    expect(within(doc).getByText('Completed orders', { selector: 'td' })).toBeInTheDocument();
    const heads = within(doc).getByTestId('tax-heads');
    expect(within(heads).getByText('CGST 9%')).toBeInTheDocument();
    expect(within(heads).getAllByText('₹89.91')).toHaveLength(2);
    expect(within(heads).getByText('₹1,178.82')).toBeInTheDocument();
    expect(within(doc).getByText('KA (state code 29)')).toBeInTheDocument();
    const rc = within(doc).getByText('Tax payable on reverse charge');
    expect(rc.nextElementSibling?.textContent).toBe('No');
    expect(within(doc).getByText('998319')).toBeInTheDocument();
    const notes = within(doc).getByTestId('credit-notes');
    expect(within(notes).getByText(/Waiver ONN\/CN\/26-27\/0001, 2 Dec 2026/)).toBeInTheDocument();
    expect(within(notes).getByText(/Round-off ₹0.37/)).toBeInTheDocument();
    expect(within(notes).getByText(/₹100.37/)).toBeInTheDocument();
  });

  test('document_kind_labels', async () => {
    setup();
    renderAt('/lab/billing');
    const table = await screen.findByRole('table', { name: 'Statements' });
    expect(within(table).getByText('Tax invoice')).toBeInTheDocument();
    expect(within(table).getByText('Statement (nothing to pay, no tax)')).toBeInTheDocument();
    expect(within(table).getByText('no number')).toBeInTheDocument();
  });

  test('gstin_form_shows_state_mismatch_from_the_server', async () => {
    const user = userEvent.setup();
    const server = setup({ 'PUT /api/v1/lab/billing/profile': () => refusal(422, 'GSTIN_STATE_MISMATCH',
      'The GSTIN must be registered in the lab\'s address state', 'gstin') });
    renderAt('/lab/billing');
    const input = await screen.findByLabelText(/^GSTIN/);
    await user.clear(input);
    await user.type(input, '27abcde1234f1z5');
    await user.click(screen.getByRole('button', { name: 'Save the GSTIN' }));
    await waitFor(() => expect(server.called('PUT /api/v1/lab/billing/profile')).toHaveLength(1));
    expect(server.called('PUT /api/v1/lab/billing/profile')[0]!.body).toEqual({ gstin: '27ABCDE1234F1Z5' });
    expect(await screen.findByText("The GSTIN must be registered in the lab's address state")).toBeInTheDocument();
    // an empty box removes it (null), and a wrong shape is refused before sending
    await user.clear(input);
    await user.type(input, 'SHORT');
    await user.click(screen.getByRole('button', { name: 'Save the GSTIN' }));
    expect(await screen.findByText('A GSTIN has 15 letters and digits.')).toBeInTheDocument();
    expect(server.called('PUT /api/v1/lab/billing/profile')).toHaveLength(1);
    server.on('PUT /api/v1/lab/billing/profile', () => json(200, { gstin: null, place_of_supply_state: 'KA' } satisfies Schemas['BillingProfileOut']));
    await user.clear(input);
    await user.click(screen.getByRole('button', { name: 'Save the GSTIN' }));
    await waitFor(() => expect(server.called('PUT /api/v1/lab/billing/profile')).toHaveLength(2));
    expect(server.called('PUT /api/v1/lab/billing/profile')[1]!.body).toEqual({ gstin: null });
  });

  test('nothing_to_pay_online', async () => {
    setup();
    renderAt('/lab/billing');
    expect(await screen.findByText(/Nothing is paid on this page/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^pay\b|pay (now|online)/i })).toBeNull();
    expect(screen.queryByRole('link', { name: /^pay\b|pay (now|online)/i })).toBeNull();
  });

  test('payments_and_usage_in_words', async () => {
    setup();
    renderAt('/lab/billing');
    const payments = await screen.findByRole('table', { name: 'Payments recorded' });
    expect(within(payments).getByText('Tax deducted at source (TDS)')).toBeInTheDocument();
    expect(within(payments).getByText('2026-27, quarter 3')).toBeInTheDocument();
    expect(within(payments).getByText('Reversed (bounced)')).toBeInTheDocument();
    expect(await screen.findByText('Orders completed: 7')).toBeInTheDocument();
    expect(screen.getByText('Orders received through your software: 2')).toBeInTheDocument();
  });

  test('lab_staff_has_no_billing_page', async () => {
    storeSession({ membershipId: LSTAFF_M.id });
    const server = fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([LSTAFF_M])) });
    renderAt('/lab/billing');
    expect(await screen.findByRole('heading', { name: 'This page is not for your role' })).toBeInTheDocument();
    expect(server.called('GET /api/v1/lab/billing/summary')).toHaveLength(0);
  });

  test('billing_page_is_axe_clean', async () => {
    const user = userEvent.setup();
    setup();
    renderAt('/lab/billing');
    await user.click(await screen.findByRole('button', { name: 'Show Tax invoice ONN/26-27/0007' }));
    await screen.findByTestId('statement');
    await expectNoAxeViolations(document.body);
  });
});
