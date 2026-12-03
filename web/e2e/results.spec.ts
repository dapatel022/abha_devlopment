/**
 * The doctor's results in the browser (plan WEB A13; results-check.sh): opening the order reads NO results (the stored
 * `results_reviewed_seq` is unchanged — owner SQL); "Show the critical result" shows the values, then the doctor
 * acknowledges (`acknowledged_at` read back); a lab's own results read never clears the clinic's flag; a correction
 * shows both versions with the old one collapsed; the PDF opened through the page is byte-for-byte the upload; a lab
 * withdrawal through the API while the page is open brings the "changed" banner within 40 s.
 */
import { createHash } from 'node:crypto';
import { expect, test } from '@playwright/test';
import { expectAxeClean, expectCleanNavigations, watchNavigations } from './support/leaks';
import { remember } from './support/secrets';
import { apiAs, freshName, freshPhone, makeClinic, makeLab, ownerSql, runId, signIn, teardown, testPdf,
  uploadReportFile, type Json, type TestClinic, type TestLab } from './support/world';

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
});
test.afterAll(async () => { await teardown(); });

const sha = (b: Buffer) => createHash('sha256').update(b).digest('hex');
const reviewedSeq = (orderId: string) => ownerSql(`SELECT coalesce(results_reviewed_seq, -1) FROM orders WHERE id = '${orderId}'`);

test('critical result: no read on open, values before acknowledge, correction, PDF, changed banner', async ({ page }) => {
  test.setTimeout(240_000);
  watchNavigations(page);
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Critical'), phone: freshPhone(), age_years: 63, sex: 'FEMALE' },
    tests: ['CBC', 'HBA1C'], urgency: 'URGENT', doctor_id: clinic.adminDoctorId,
    lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-res-${runId()}` });
  const orderId = String(order.id);
  for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/${step}`);
  const pdf = testPdf();
  const v1 = await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${orderId}/reports`, {
    file_id: await uploadReportFile(lab, orderId, pdf), tests: ['CBC'], critical: true,
    values: [{ test_code: 'HB', value_quantity: '5.1', unit: 'g/dL', reference_low: '12.0', reference_high: '15.5',
      flag: 'CRITICAL_LOW' }] }, { 'Idempotency-Key': `web-e2e-res-r1-${runId()}` });

  // A lab's own read never clears the clinic's flag.
  const before = await reviewedSeq(orderId);
  await apiAs(lab).must(200, 'GET', `/api/v1/lab/orders/${orderId}/results`);
  expect(await reviewedSeq(orderId)).toBe(before);
  expect((await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}`)).critical_unacknowledged).toBe(true);

  // The clinic's admin — a self-linked doctor, the order is in their name — opens the order: no results read.
  await signIn(page, clinic.adminPhone);
  await page.goto(`/orders/${orderId}`);
  const panel = page.getByTestId('critical-panel');
  await expect(panel).toBeVisible();
  await expect(panel.getByRole('button', { name: /acknowledge/i })).toHaveCount(0);
  expect(await reviewedSeq(orderId)).toBe(before);

  await panel.getByRole('button', { name: 'Show the critical result (records your review)' }).click();
  await expect(panel.getByTestId('critical-values')).toContainText('5.1 g/dL');
  await expect(panel.getByTestId('critical-values')).toContainText('Critical low');
  expect(await reviewedSeq(orderId)).not.toBe(before);      // the press was the review
  await expectAxeClean(page);
  await panel.getByRole('button', { name: 'I have seen this critical result — acknowledge it' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, acknowledge it' }).click();
  await expect(page.getByText(/Critical result acknowledged by .* at/)).toBeVisible();
  expect(await ownerSql(`SELECT count(*) FROM critical_alerts WHERE order_id = '${orderId}' AND acknowledged_at IS NOT NULL`))
    .toBe('1');

  // The PDF through the page's two presses is the upload.
  const results = page.getByTestId('results');
  await results.getByTestId('version-1').getByRole('button', { name: 'Get the report PDF' }).click();
  const href = await results.getByRole('link', { name: 'Open the PDF' }).getAttribute('href');
  expect(href).toMatch(/^\/api\/v1\/files\/onf_/);
  remember(href!.split('/').pop()!);
  const got = await page.request.get(href!);
  expect(got.status()).toBe(200);
  expect(sha(Buffer.from(await got.body()))).toBe(sha(pdf));

  // A correction through the API; the page re-reads results on the banner's button: both versions, the old collapsed.
  const v2 = await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${orderId}/reports/${String(v1.id)}/correction`, {
    file_id: await uploadReportFile(lab, orderId, testPdf()), reason: 'TRANSCRIPTION_ERROR',
    values: [{ test_code: 'HB', value_quantity: '15.1', unit: 'g/dL', flag: 'NORMAL' }] },
  { 'Idempotency-Key': `web-e2e-res-r2-${runId()}` });
  const banner = page.locator('.changed-banner');
  await expect(banner).toBeVisible({ timeout: 40_000 });
  await banner.getByRole('button', { name: 'Reload results (records your review)' }).click();
  await expect(results.getByTestId('version-2')).toContainText('Corrected on');
  const old = results.getByTestId('version-1');
  await expect(old).not.toHaveAttribute('open');
  await expect(old).toContainText('Replaced on');
  await banner.getByRole('button', { name: 'Reload order' }).click();
  await expect(banner).toHaveCount(0);

  // A withdrawal while the page is open → the banner within 40 s (the /seq poll runs every 30 s).
  await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/reports/${String(v2.id)}/withdraw`, { reason: 'WRONG_FILE' });
  await expect(page.locator('.changed-banner')).toContainText(/This order changed since \d{2}:\d{2} IST/, { timeout: 40_000 });
  const seen = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}/results`);
  expect((seen.reports as Json[]).find((r) => r.version === 2)?.status).toBe('WITHDRAWN');
  expectCleanNavigations(page);
});
