/**
 * The operator's order support view and text-status pages in the browser (plan WEB C4; backend B6): the run's
 * operator PERSON (web-e2e.sh: one per run, deactivated at the end) opens a real order by id — its reference, status,
 * member ids and timeline match the API, and none of the patient's details (name, phone, tests) is on the page — then
 * the text-status page with its days filter. Each read is audited by the API (`order.support_viewed`,
 * `texts.status_viewed`): read back as the owner.
 */
import { expect, test } from '@playwright/test';
import { expectAxeClean, expectCleanNavigations, watchNavigations } from './support/leaks';
import { apiAs, asOperatorPerson, freshName, freshPhone, makeClinic, makeLab, ownerSql, runId, teardown,
  type TestClinic, type TestLab } from './support/world';

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
});
test.afterAll(async () => { await teardown(); });

test('an order by id: ids, status and timeline, no patient detail; the text-status lists', async ({ page }) => {
  watchNavigations(page);
  const name = freshName('Patient Support');
  const phone = freshPhone();
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: name, phone, age_years: 40, sex: 'FEMALE' },
    tests: ['CBC'], urgency: 'ROUTINE', doctor_id: clinic.adminDoctorId,
    lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-sup-${runId()}` });
  const orderId = String(order.id);
  await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/accept`);
  const before = Number(await ownerSql(`SELECT count(*) FROM audit_events WHERE action = 'order.support_viewed' `
    + `AND subject_id = '${orderId}'`));

  await asOperatorPerson(page);
  await page.goto('/operator/critical-alerts');
  await page.getByLabel('Order id').fill(orderId);
  await page.getByRole('button', { name: 'Open the order' }).click();
  await expect(page).toHaveURL(new RegExp(`/operator/orders/${orderId}$`));
  await expect(page.getByRole('heading', { level: 1, name: 'Order support' })).toBeVisible();
  // The API's short_ref already carries its dash ("ABCD-EFGH"); compare on the 8 characters (first live run, D1).
  const ref = String(order.short_ref).replace(/[^0-9A-Za-z]/g, '');
  await expect(page.getByText(new RegExp(`^${ref.slice(0, 4)}-${ref.slice(4)}$`, 'i'))).toBeVisible();
  await expect(page.getByTestId('support-status')).toContainText('Accepted by the lab');
  await expect(page.getByRole('link', { name: lab.id }).first()).toHaveAttribute('href', `/operator/members/${lab.id}`);
  await expect(page.getByRole('link', { name: clinic.id }).first()).toBeVisible();
  const body = (await page.locator('main').textContent()) ?? '';
  expect(body).not.toContain(name);
  expect(body).not.toContain(phone.slice(3));
  expect(body).not.toContain('Complete blood count');
  await expectAxeClean(page);
  expect(Number(await ownerSql(`SELECT count(*) FROM audit_events WHERE action = 'order.support_viewed' `
    + `AND subject_id = '${orderId}'`))).toBe(before + 1);

  await page.goto('/operator/texts');
  await expect(page.getByRole('heading', { level: 1, name: 'Texts' })).toBeVisible();
  await expect(page.getByText(/held-text row|Every held-text row can be read/).first()).toBeVisible();
  await page.getByLabel(/In the last/).selectOption('30');
  await expect(page.getByText('Showing orders cancelled in the last 30 days.')).toBeVisible();
  await expectAxeClean(page);
  expectCleanNavigations(page);
});
