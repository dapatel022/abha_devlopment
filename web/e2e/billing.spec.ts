/**
 * Operator billing (plan WEB A25a/A25b; money-check.sh plans, issue, payment, reversal, TDS) for a fresh test lab,
 * against the LIVE API with the harness's operator key: every route the operator pages call, with the bodies they send
 * and the fields they read — read back.
 *
 * The browser half (the run's operator person pressing the buttons) is PENDING on plan task B6: no
 * `deactivate-operator-user` exists, so a run may not create an operator login it cannot close (ledger ruling A7).
 */
import { expect, test } from '@playwright/test';
import { expectAxeClean } from './support/leaks';
import { asOperatorPerson, makeLab, operator, ownerSql, runId, teardown, type Json, type TestLab } from './support/world';

test.describe.configure({ mode: 'serial' });
let lab: TestLab;
let month = '';
let today = '';
let statementTotal = 0;
test.beforeAll(async () => {
  lab = await makeLab();
  month = await ownerSql("SELECT to_char(india_month(now()), 'YYYY-MM')");
  today = await ownerSql("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date");
});
test.afterAll(async () => { await teardown(); });

const key = (what: string) => ({ 'Idempotency-Key': `web-e2e-bill-${what}-${runId()}` });
const keysOf = (o: Json) => Object.keys(o).sort();

test('A25a: price lists, a plan by whole months (replayed by its key), an issue run, the statement, DHIS', async () => {
  const lists = await operator.must(200, 'GET', '/api/v1/admin/billing/price-lists');
  expect(lists.items.length).toBeGreaterThan(0);
  for (const f of ['price_list_version', 'effective_from', 'standard_monthly_paise', 'gst_rate_bp', 'per_order_fee_enabled']) {
    expect(lists.items[0]).toHaveProperty(f);
  }

  const plan = { plan: 'STANDARD', effective_from: month, reason: 'web e2e' };
  const first = await operator.must(201, 'POST', `/api/v1/admin/billing/labs/${lab.id}/plan`, plan, key('plan'));
  const again = await operator.must(201, 'POST', `/api/v1/admin/billing/labs/${lab.id}/plan`, plan, key('plan'));
  expect(again.assignment_id).toBe(first.assignment_id);
  expect(first.effective_from).toBe(month);
  const noKey = await operator.call('POST', `/api/v1/admin/billing/labs/${lab.id}/plan`, plan);
  expect(noKey.status).toBe(422);

  const run = await operator.must(200, 'POST', '/api/v1/admin/billing/statements/issue',
    { through: month, lab_id: lab.id, allow_open_month: true });
  expect(run.results).toHaveLength(1);
  const r = run.results[0];
  expect(keysOf(r)).toEqual(['already_issued', 'billing_month', 'credit_note_ids', 'error', 'lab_id', 'skipped', 'statement_id']);
  expect(r.error).toBeNull();
  expect(r.statement_id).toBeTruthy();
  const rerun = await operator.must(200, 'POST', '/api/v1/admin/billing/statements/issue',
    { through: month, lab_id: lab.id, allow_open_month: true });
  expect(rerun.results[0].already_issued).toBe(true);
  expect(rerun.results[0].statement_id).toBe(r.statement_id);

  const st = await operator.must(200, 'GET', `/api/v1/admin/billing/statements/${r.statement_id}`);
  for (const f of ['document_kind', 'invoice_no', 'billing_month', 'lines', 'taxable_paise', 'cgst_paise', 'sgst_paise', 'igst_paise',
    'cgst_rate_bp', 'total_paise', 'place_of_supply_state', 'place_of_supply_code', 'reverse_charge', 'credit_notes', 'supplier',
    'recipient', 'trial', 'billing_plan', 'price_list_version', 'sac_code', 'issued_on', 'due_on']) expect(st).toHaveProperty(f);
  expect(st.billing_month).toBe(month);
  expect(st.lab_id).toBe(lab.id);
  statementTotal = Number(st.total_paise);
  const listed = await operator.must(200, 'GET', `/api/v1/admin/billing/statements?lab_id=${lab.id}`);
  expect(listed.items.map((s: Json) => s.statement_id)).toContain(r.statement_id);

  const dhis = await operator.must(200, 'GET', `/api/v1/admin/billing/dhis?month=${month}`);
  for (const f of ['rate_category', 'scheme_active', 'past_claim_window', 'network_conditions', 'labs', 'note']) expect(dhis).toHaveProperty(f);
});

test('A25b: a payment (again → 200, the same payment), an ABHA-shaped reference refused, a reversal, TDS awaited, dues and the summary', async () => {
  const reference = `WEBUPI${runId()}`;
  // The price list in force bills the STANDARD plan monthly (money-check.sh: ₹999 + GST), so the lab owes money.
  expect(statementTotal).toBeGreaterThan(0);
  const amount = statementTotal;
  const pay = { amount_paise: amount, method: 'UPI', reference, received_on: today };
  const made = await operator.call('POST', `/api/v1/admin/billing/labs/${lab.id}/payments`, pay);
  expect(made.status).toBe(201);
  const repeat = await operator.call('POST', `/api/v1/admin/billing/labs/${lab.id}/payments`, pay);
  expect(repeat.status).toBe(200);
  expect(repeat.body.payment_id).toBe(made.body.payment_id);

  const abha = await operator.call('POST', `/api/v1/admin/billing/labs/${lab.id}/payments`,
    { amount_paise: 100, method: 'UPI', reference: '12-3456-7890-1234', received_on: today });
  expect(abha.status).toBe(422);
  expect(abha.body.detail.code).toBe('IDENTIFIER_IN_TEXT');

  const reversed = await operator.must(201, 'POST', `/api/v1/admin/billing/payments/${made.body.payment_id}/reverse`,
    { reason: 'ENTERED_IN_ERROR' }, key('reverse'));
  expect(reversed.payment_kind).toBe('REVERSAL');
  expect(reversed.reverses_payment_id).toBe(made.body.payment_id);

  const summary = await operator.must(200, 'GET', `/api/v1/admin/billing/labs/${lab.id}/summary`);
  for (const f of ['balance_paise', 'billing_stage', 'billing_plan', 'plan_monthly_paise', 'order_fee_paise', 'tds_held_paise',
    'credit_explanation', 'next_billing_plan', 'oldest_unpaid_due_on']) expect(summary).toHaveProperty(f);
  expect(summary.balance_paise).toBe(statementTotal);

  const dues = await operator.must(200, 'GET', '/api/v1/admin/billing/dues');
  const mine = (dues.items as Json[]).find((d) => d.lab_id === lab.id);
  {
    expect(mine).toBeTruthy();
    expect(mine).toHaveProperty('billing_stage_note');
    const m = Number(today.slice(5, 7));
    const y = Number(today.slice(0, 4));
    const start = m >= 4 ? y : y - 1;
    const fy = `${start}-${String((start + 1) % 100).padStart(2, '0')}`;
    const quarter = m <= 3 ? 4 : m <= 6 ? 1 : m <= 9 ? 2 : 3;
    const hold = await operator.must(201, 'POST', `/api/v1/admin/billing/labs/${lab.id}/tds-awaited`,
      { amount_paise: 1, financial_year: fy, quarter }, key('tds'));
    const holds = await operator.must(200, 'GET', `/api/v1/admin/billing/labs/${lab.id}/tds-awaited`);
    expect((holds.items as Json[]).map((h) => h.tds_awaited_id)).toContain(hold.tds_awaited_id);
    const cancelled = await operator.must(201, 'POST', `/api/v1/admin/billing/tds-awaited/${hold.tds_awaited_id}/cancel`,
      undefined, key('tds-cancel'));
    expect(cancelled.cancelled).toBe(true);
  }
});

test('the operator reads the lab\'s billing in the browser', async ({ page }) => {
  // Plan WEB C4 (with B6): the run's operator PERSON. The writes above went through the API; here the pages show them.
  await asOperatorPerson(page);
  await page.goto(`/operator/billing/labs/${lab.id}`);
  await expect(page.getByRole('heading', { level: 1, name: 'Lab billing' })).toBeVisible();
  await expect(page.getByText(lab.id).first()).toBeVisible();
  await expectAxeClean(page);
  await page.goto('/operator/billing');
  await expect(page.getByRole('heading', { level: 1, name: 'Billing documents' })).toBeVisible();
  await expectAxeClean(page);
});
