import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { expectNoAxeViolations } from '../../test/axe';
import { LAB_ID, LAB_SUMMARY, operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });

const ST_ID = '57a7e000-0000-4000-8000-000000000001';
const PRICE: Op['PriceListOut'] = { price_list_version: 2, effective_from: '2026-12', loaded_at: '2026-11-28T05:00:00Z', standard_monthly_paise: 99900,
  api_monthly_paise: 299900, order_completed_paise: 0, api_order_paise: 500, abha_report_paise: 0, gst_rate_bp: 1800, sac_code: '998319',
  per_order_fee_enabled: false };
const SUMMARY: Op['StatementSummaryOut'] = { statement_id: ST_ID, lab_id: LAB_ID, billing_month: '2026-11', document_kind: 'TAX_INVOICE', invoice_no: 'ONN/26-27/0007',
  issued_on: '2026-12-01', due_on: '2026-12-16', total_paise: 117882 };
const STATEMENT: Op['StatementOut'] = { ...SUMMARY, billing_plan: 'STANDARD', price_list_version: 2, trial: false, reverse_charge: false, sac_code: '998319',
  place_of_supply_state: 'KA', place_of_supply_code: '29',
  supplier: { name: 'Order Network – TEST ONLY', address: '1 Test Road', gstin: '29AAACN1234Q1Z6', state: 'KA' },
  recipient: { name: 'Hill Diagnostics', address: '5 Hill Road', gstin: null, state: 'KA' },
  lines: [{ item: 'PLAN_MONTHLY', description: 'Standard plan, November 2026', quantity: 1, unit_paise: 99900, amount_paise: 99900 }],
  taxable_paise: 99900, cgst_rate_bp: 900, cgst_paise: 8991, sgst_rate_bp: 900, sgst_paise: 8991, igst_rate_bp: 0, igst_paise: 0,
  total_paise: 117882, credit_notes: [{ credit_note_no: 'ONN/CN/26-27/0001', credit_note_kind: 'WAIVER', issued_on: '2026-12-02',
    taxable_paise: 8475, cgst_paise: 763, sgst_paise: 762, igst_paise: 0, round_off_paise: 0, total_paise: 10000 }] };

function billing(extra: Record<string, Handler> = {}) {
  return operatorServer({
    'GET /api/v1/admin/billing/price-lists': () => json(200, { items: [PRICE] } satisfies Op['PriceListsOut']),
    'GET /api/v1/admin/billing/statements': () => json(200, { items: [SUMMARY] } satisfies Op['StatementsOut']),
    [`GET /api/v1/admin/billing/statements/${ST_ID}`]: () => json(200, STATEMENT),
    'GET /api/v1/admin/billing/dues': () => json(200, { items: [] } satisfies Op['DuesOut']),
    ...extra,
  });
}

describe('operator billing documents', () => {
  test('price_lists_read_only', async () => {
    billing();
    renderAt('/operator/billing');
    const section = (await screen.findByRole('heading', { name: 'Price lists' })).closest('section')!;
    await within(section).findByText('v2');
    expect(within(section).getByText('₹999.00')).toBeInTheDocument();
    expect(within(section).getByText('18%')).toBeInTheDocument();
    expect(within(section).getByText('switched off')).toBeInTheDocument();
    expect(within(section).queryAllByRole('button')).toHaveLength(0);
    expect(within(section).queryAllByRole('textbox')).toHaveLength(0);
  });

  test('issue_run_shows_each_result_and_skipped_billing_starts_later', async () => {
    const user = userEvent.setup();
    const server = billing({ 'POST /api/v1/admin/billing/statements/issue': () => json(200, { results: [
      { lab_id: 'lab-a', billing_month: '2026-11', statement_id: 's1', already_issued: false, error: null, credit_note_ids: [], skipped: null },
      { lab_id: 'lab-b', billing_month: '2026-11', statement_id: 's2', already_issued: true, error: null, credit_note_ids: [], skipped: null },
      { lab_id: 'lab-c', billing_month: '2026-12', statement_id: null, already_issued: false, error: null, credit_note_ids: [], skipped: 'BILLING_STARTS_LATER' },
    ] } satisfies Op['IssueResultsOut']) });
    renderAt('/operator/billing');
    fireEvent.change(await screen.findByLabelText(/^Up to and including the month/), { target: { value: '2026-11' } });
    await user.click(screen.getByRole('button', { name: 'Issue' }));
    // Asked first, restating the scope (web review r1, UX-11).
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, issue them' }));
    const table = await screen.findByRole('table', { name: 'Results' });
    const rows = within(table).getAllByRole('row').slice(1).map((r) => r.textContent);
    expect(rows).toEqual(['lab-aNov 2026 Issued', 'lab-bNov 2026Already issued earlier',
      'lab-cDec 2026Skipped: billing for this lab starts in a later month']);
    expect(server.called('POST /api/v1/admin/billing/statements/issue')[0]!.body).toEqual({ through: '2026-11' });
  });

  test('per_order_fee_not_allowed_offers_reissue_with_order_fee_zero', async () => {
    const user = userEvent.setup();
    const server = billing({ 'POST /api/v1/admin/billing/statements/issue': (c) => json(200, { results: [
      (c.body as { order_fee_zero?: boolean }).order_fee_zero
        ? { lab_id: 'lab-a', billing_month: '2026-11', statement_id: 's9', already_issued: false, error: null, credit_note_ids: [], skipped: null }
        : { lab_id: 'lab-a', billing_month: '2026-11', statement_id: null, already_issued: false, error: 'PER_ORDER_FEE_NOT_ALLOWED', credit_note_ids: [], skipped: null },
    ] } satisfies Op['IssueResultsOut']) });
    renderAt('/operator/billing');
    fireEvent.change(await screen.findByLabelText(/^Up to and including the month/), { target: { value: '2026-12' } });
    await user.click(screen.getByRole('button', { name: 'Issue' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, issue them' }));
    expect(await screen.findByText(/per-order fee, which is switched off/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Issue it again with the order fee at ₹0' }));
    await user.click(within(screen.getByRole('dialog', { name: 'Issue it again with the order fee at ₹0?' }))
      .getByRole('button', { name: 'Yes, issue them' }));
    await waitFor(() => expect(server.called('POST /api/v1/admin/billing/statements/issue')).toHaveLength(2));
    expect(server.called('POST /api/v1/admin/billing/statements/issue')[1]!.body)
      .toEqual({ through: '2026-11', lab_id: 'lab-a', order_fee_zero: true });
    await waitFor(() => expect(within(screen.getByRole('table', { name: 'Results' })).getByText('Issued')).toBeInTheDocument());
  });

  test('statement_detail_and_waiver_with_round_off', async () => {
    const user = userEvent.setup();
    const server = billing({ [`POST /api/v1/admin/billing/statements/${ST_ID}/waive`]: () => json(201, { credit_note_id: 'cn2',
      credit_note_no: 'ONN/CN/26-27/0002', credit_note_kind: 'WAIVER', against_statement_id: ST_ID, issued_on: '2026-12-03',
      taxable_paise: 42373, cgst_paise: 3814, sgst_paise: 3813, igst_paise: 0, round_off_paise: -1, total_paise: 49999 } satisfies Op['CreditNoteOut']) });
    renderAt('/operator/billing');
    await user.click(await screen.findByRole('button', { name: 'Open ONN/26-27/0007' }));
    const article = await screen.findByRole('article');
    expect(within(article).getAllByRole('heading', { level: 3 })[0]).toHaveTextContent('Tax invoice ONN/26-27/0007 — Nov 2026');
    const heads = within(article).getByTestId('tax-heads');
    expect(heads).toHaveTextContent('Taxable value₹999.00');
    expect(heads).toHaveTextContent('CGST 9%₹89.91');
    expect(heads).toHaveTextContent('SGST 9%₹89.91');
    expect(heads).toHaveTextContent('Total₹1,178.82');
    expect(heads).not.toHaveTextContent('IGST');
    expect(within(article).getByText('KA — 29')).toBeInTheDocument();
    expect(within(article).getByTestId('credit-notes')).toHaveTextContent('Waiver ONN/CN/26-27/0001');
    expect(within(article).getByTestId('credit-notes')).toHaveTextContent('Round-off ₹0.00');
    await user.type(within(article).getByLabelText(/^Amount in rupees/), '499.99');
    await user.selectOptions(within(article).getByLabelText(/^Reason/), 'GOODWILL');
    await user.click(within(article).getByRole('button', { name: 'Issue the waiver credit note' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, issue it' }));
    expect(await within(article).findByText('Credit note ONN/CN/26-27/0002 issued for ₹499.99 (round-off −₹0.01).')).toBeInTheDocument();
    const call = server.called(`POST /api/v1/admin/billing/statements/${ST_ID}/waive`)[0]!;
    expect(call.body).toEqual({ amount_paise: 49999, reason: 'GOODWILL' });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('waiver_amount_with_3_decimals_refused_before_sending', async () => {
    const user = userEvent.setup();
    const server = billing();
    renderAt('/operator/billing');
    await user.click(await screen.findByRole('button', { name: 'Open ONN/26-27/0007' }));
    const article = await screen.findByRole('article');
    await user.type(within(article).getByLabelText(/^Amount in rupees/), '1.005');
    await user.selectOptions(within(article).getByLabelText(/^Reason/), 'OTHER');
    await user.click(within(article).getByRole('button', { name: 'Issue the waiver credit note' }));
    expect(await within(article).findByText('Enter an amount in rupees with at most 2 decimals.')).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/billing/statements/${ST_ID}/waive`)).toHaveLength(0);
  });

  test('plan_assignment_whole_months_with_an_idempotency_key', async () => {
    const user = userEvent.setup();
    let calls = 0;
    const server = billing({ [`POST /api/v1/admin/billing/labs/${LAB_ID}/plan`]: () => { calls += 1;
      return calls === 1 ? refusal(503, 'X', 'busy') : json(201, { assignment_id: 'p1', lab_id: LAB_ID, billing_plan: 'STANDARD',
        effective_from: '2027-01', trial_until: null, assigned_at: '2026-12-03T08:35:00Z' } satisfies Op['PlanAssignmentOut']); } });
    server.on(`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`, () => json(200, LAB_SUMMARY));
    server.on(`GET /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`, () => json(200,
      { items: [] } satisfies Op['TdsAwaitedListOut']));
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = (await screen.findByRole('heading', { name: 'Assign a plan' })).closest('section')!;
    await user.selectOptions(within(box).getByLabelText(/^Plan/), 'STANDARD');
    expect(within(box).getByLabelText(/^From the month/)).toHaveAttribute('type', 'month');
    fireEvent.change(within(box).getByLabelText(/^From the month/), { target: { value: '2027-01' } });
    await user.type(within(box).getByLabelText(/^Reason for the record/), 'Agreed by phone');
    await user.click(within(box).getByRole('button', { name: 'Assign the plan' }));
    await within(box).findByRole('alert');
    await user.click(within(box).getByRole('button', { name: 'Assign the plan' }));
    expect(await within(box).findByText('Standard plan from Jan 2027.')).toBeInTheDocument();
    const [a, b] = server.called(`POST /api/v1/admin/billing/labs/${LAB_ID}/plan`);
    expect(a!.body).toEqual({ plan: 'STANDARD', effective_from: '2027-01', reason: 'Agreed by phone' });
    expect(a!.headers.get('Idempotency-Key')).toBeTruthy();
    expect(b!.headers.get('Idempotency-Key')).toBe(a!.headers.get('Idempotency-Key'));
  });

  test('billing_documents_are_axe_clean', async () => {
    const user = userEvent.setup();
    billing();
    const { container } = renderAt('/operator/billing');
    await user.click(await screen.findByRole('button', { name: 'Open ONN/26-27/0007' }));
    await screen.findByRole('article');
    await expectNoAxeViolations(container);
  });
});

describe('DHIS', () => {
  const DHIS: Op['DhisOut'] = { billing_month: '2026-10', scheme_active: false, rate_category: 'CATEGORY_2', past_claim_window: true,
    network_conditions: ['WASA audit passed', 'ABDM v3 compliant'], network_eligible: false, network_counted: 0, network_facilities: 3,
    network_amount_paise: null, note: 'The scheme ended on 30 Sep 2026; counts are shown for the record.',
    labs: [{ lab_id: 'lab-a', hfr_id: 'IN2900000001', published: 140, counted: 40, eligible: true, amount_paise: null }] };

  test('dhis_shows_rate_category_conditions_and_past_claim_window', async () => {
    const user = userEvent.setup();
    const server = operatorServer({ 'GET /api/v1/admin/billing/dhis': () => json(200, DHIS) });
    renderAt('/operator/dhis');
    fireEvent.change(await screen.findByLabelText(/^Month/), { target: { value: '2026-10' } });
    await user.click(screen.getByRole('button', { name: 'Show' }));
    expect(await screen.findByTestId('past-window')).toHaveAttribute('role', 'alert');
    expect(screen.getByText('CATEGORY_2')).toBeInTheDocument();
    expect(screen.getByTestId('scheme')).toHaveTextContent('has ENDED');
    expect(within(screen.getByTestId('conditions')).getAllByRole('listitem').map((l) => l.textContent))
      .toEqual(['WASA audit passed', 'ABDM v3 compliant']);
    expect(screen.getByTestId('dhis-note')).toHaveTextContent(DHIS.note!);
    expect(new URL(server.called('GET /api/v1/admin/billing/dhis')[0]!.url, 'http://x').searchParams.get('month')).toBe('2026-10');
  });

  test('dhis_is_axe_clean', async () => {
    const user = userEvent.setup();
    operatorServer({ 'GET /api/v1/admin/billing/dhis': () => json(200, DHIS) });
    const { container } = renderAt('/operator/dhis');
    fireEvent.change(await screen.findByLabelText(/^Month/), { target: { value: '2026-10' } });
    await user.click(screen.getByRole('button', { name: 'Show' }));
    await screen.findByTestId('past-window');
    await expectNoAxeViolations(container);
  });
});
