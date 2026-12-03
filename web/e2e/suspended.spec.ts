/**
 * R-01 in the browser (plan WEB D1 Step 3; release-1-progress.md R-01, plan W-9): a suspended member FINISHES the work
 * it already has.
 *  1. The run's operator PERSON suspends the clinic on its member page → the clinic cannot place a new order (403), but
 *     its doctor still opens the critical result and acknowledges it in the browser (read back).
 *  2. The operator suspends the lab → it is off the lab list, but its admin still attaches a report, in the browser, to
 *     an order the lab accepted before (read back through the clinic's API).
 * Both suspensions are lifted again at the end (through the API), so the run leaves no suspended member behind.
 */
import { expect, test, type Page } from '@playwright/test';
import { expectAxeClean, expectCleanNavigations, watchNavigations } from './support/leaks';
import { apiAs, asOperatorPerson, freshName, freshPhone, makeClinic, makeLab, operator, ownerSql, runId, signIn,
  teardown, testPdf, uploadReportFile, type Json, type TestClinic, type TestLab } from './support/world';

test.describe.configure({ mode: 'serial' });

let clinic: TestClinic;
let lab: TestLab;
let critical: string;     // an order with a critical result nobody acknowledged
let accepted: string;     // an order the lab accepted and sampled, nothing reported yet
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
  const order = async (key: string, urgency: string) => String((await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Suspended'), phone: freshPhone(), age_years: 52, sex: 'MALE' },
    tests: ['CBC', 'HBA1C'], urgency, doctor_id: clinic.adminDoctorId,
    lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-susp-${key}-${runId()}` })).id);
  critical = await order('crit', 'URGENT');
  accepted = await order('acc', 'ROUTINE');
  for (const id of [critical, accepted]) {
    for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${id}/${step}`);
  }
  await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${critical}/reports`, {
    file_id: await uploadReportFile(lab, critical, testPdf()), tests: ['CBC'], critical: true,
    values: [{ test_code: 'HB', value_quantity: '5.3', unit: 'g/dL', reference_low: '12.0', reference_high: '15.5',
      flag: 'CRITICAL_LOW' }] }, { 'Idempotency-Key': `web-e2e-susp-rep-${runId()}` });
});
test.afterAll(async () => {
  for (const id of [clinic?.id, lab?.id].filter(Boolean) as string[]) {
    const seen = await operator.must(200, 'GET', `/api/v1/admin/members/${id}`);
    if (seen.profile?.suspended) await operator.must(200, 'POST', `/api/v1/admin/members/${id}/unsuspend`, {});
  }
  await teardown();
});

/** The operator suspends a member on its page, for "The network team is reviewing it", after the confirmation. */
async function suspendInBrowser(page: Page, memberId: string): Promise<void> {
  await page.goto(`/operator/members/${memberId}`);
  const box = page.getByRole('region', { name: 'Suspend', exact: true });
  await box.getByLabel(/^Reason/).selectOption('OPERATOR_REVIEW');
  await box.getByRole('button', { name: 'Suspend this member' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('It can finish work already started and read results');
  await dialog.getByRole('button', { name: 'Yes, do it' }).click();
  await expect(dialog).toHaveCount(0);
  const seen = await operator.must(200, 'GET', `/api/v1/admin/members/${memberId}`);
  expect([seen.profile.suspended, seen.profile.suspension_reason]).toEqual([true, 'OPERATOR_REVIEW']);
}

test('1. a suspended clinic: no new order, but its doctor reads and acknowledges the critical result', async ({ page, browser }) => {
  watchNavigations(page);
  const opContext = await browser.newContext();
  const op = await opContext.newPage();
  watchNavigations(op);
  await asOperatorPerson(op);
  await suspendInBrowser(op, clinic.id);
  await expectAxeClean(op);

  const refused = await apiAs(clinic).call('POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Refused'), phone: freshPhone(), age_years: 30, sex: 'FEMALE' },
    tests: ['CBC'], urgency: 'ROUTINE', doctor_id: clinic.adminDoctorId, lab_choice: { mode: 'ASK_PATIENT' },
  }, { 'Idempotency-Key': `web-e2e-susp-new-${runId()}` });
  expect(refused.status).toBe(403);

  await signIn(page, clinic.adminPhone);
  await page.goto(`/orders/${critical}`);
  const panel = page.getByTestId('critical-panel');
  await panel.getByRole('button', { name: 'Show the critical result (records your review)' }).click();
  await expect(panel.getByTestId('critical-values')).toContainText('5.3 g/dL');
  await panel.getByRole('button', { name: 'I have seen this critical result — acknowledge it' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, acknowledge it' }).click();
  await expect(page.getByText(/Critical result acknowledged by .* at/)).toBeVisible();
  expect(await ownerSql(`SELECT count(*) FROM critical_alerts WHERE order_id = '${critical}' AND acknowledged_at IS NOT NULL`))
    .toBe('1');
  await expectAxeClean(page);
  expectCleanNavigations(page);
  expectCleanNavigations(op);
  await opContext.close();
});

test('2. a suspended lab: off the list, but it still reports an order it accepted (W-9)', async ({ page, browser }) => {
  watchNavigations(page);
  // The lab list a second (not suspended) clinic sees for this pincode, searched by the lab's name.
  const other = await makeClinic();
  const listed = async () => ((await apiAs(other).must(200, 'GET', `/api/v1/lab-list?tests=CBC&pincode=${lab.pincode}`
    + `&name=${encodeURIComponent(lab.name.replace(/[-\s]+TEST ONLY$/, ''))}&limit=20`)).items as Json[])
    .some((l) => l.lab_id === lab.id);
  expect(await listed()).toBe(true);
  const opContext = await browser.newContext();
  const op = await opContext.newPage();
  await asOperatorPerson(op);
  await suspendInBrowser(op, lab.id);
  await opContext.close();
  expect(await listed()).toBe(false);      // no new business (R-01)

  await signIn(page, lab.adminPhone);
  await page.goto(`/lab/orders/${accepted}`);
  const form = page.getByRole('form', { name: 'Send a report' });
  await form.getByLabel('Report PDF').setInputFiles({ name: 'report.pdf', mimeType: 'application/pdf', buffer: testPdf() });
  await form.getByRole('button', { name: 'Upload the PDF' }).click();
  await expect(form.getByText(/Uploaded: report.pdf/)).toBeVisible();
  await form.getByRole('checkbox', { name: /Complete blood count/ }).check();
  await form.getByRole('checkbox', { name: /This report is for/ }).check();
  await form.getByRole('button', { name: 'Attach the report to this order' }).click();
  await expect(page.getByText('Report version 1 was sent.')).toBeVisible();
  const seen = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${accepted}/results`);
  const reports = seen.reports as Json[];
  expect(reports.map((r) => [r.version, r.status, r.tests])).toEqual([[1, 'CURRENT', ['CBC']]]);
  expect(await ownerSql(`SELECT status FROM orders WHERE id = '${accepted}'`)).toBe('REPORT_READY');
  await expectAxeClean(page);
  expectCleanNavigations(page);
});
