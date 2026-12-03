/**
 * The patient's results on a phone (plan WEB A21; results-check.sh patient steps): the lab reports through the API, the
 * RESULT link from the captured text → the code → the results (values, the test still pending) → the PDF downloaded
 * through the page's two presses is byte-for-byte the upload (SHA-256) → "Yes" → the stored latest answer is AGREED →
 * "No" → DECLINED (read back as the owner, as results-check.sh does).
 */
import { createHash } from 'node:crypto';
import { devices, expect, test } from '@playwright/test';
import { latestCode, latestLink, markMessages } from './support/captured';
import { expectAxeClean, expectCleanNavigations, expectNoPatientDataInBrowser, watchNavigations } from './support/leaks';
import { remember, remembered } from './support/secrets';
import { apiAs, freshHfrId, freshName, freshPhone, makeClinic, makeLab, ownerSql, runId, teardown, testPdf,
  uploadReportFile, rememberPatientSession, type TestClinic, type TestLab } from './support/world';

const PIXEL = devices['Pixel 7'];
test.use({ viewport: PIXEL.viewport, userAgent: PIXEL.userAgent, deviceScaleFactor: PIXEL.deviceScaleFactor,
  isMobile: PIXEL.isMobile, hasTouch: PIXEL.hasTouch });

const ABHA_NUMBER = '91-4455-6677-8812';   // fictional, as results-check.sh
remember('91445566778812');
const sha = (b: Buffer) => createHash('sha256').update(b).digest('hex');

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab({ hfrId: freshHfrId() });
});
test.afterAll(async () => { await teardown(); });

async function latestAnswer(orderId: string): Promise<string> {
  return ownerSql(`SELECT decision || '|' || channel FROM abha_agreements WHERE order_id = '${orderId}' ORDER BY seq DESC LIMIT 1`);
}

test('RESULT link → code → results → the same PDF → yes, then no, to ABHA', async ({ page }) => {
  watchNavigations(page);
  const phone = freshPhone();
  const fullName = freshName('Patient Results');
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: fullName, phone, age_years: 51, sex: 'FEMALE', abha_number: ABHA_NUMBER },
    tests: ['CBC', 'HBA1C'], urgency: 'ROUTINE', doctor_id: clinic.adminDoctorId,
    lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-pr-${runId()}` });
  const orderId = String(order.id);
  for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/${step}`);
  const pdf = testPdf();
  const fileId = await uploadReportFile(lab, orderId, pdf);
  const before = await markMessages(phone);
  await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${orderId}/reports`, { file_id: fileId, tests: ['CBC'],
    values: [{ test_code: 'HB', value_quantity: '13.5791', unit: 'g/dL', reference_low: '12.0', reference_high: '15.5',
      flag: 'NORMAL' }] }, { 'Idempotency-Key': `web-e2e-rep-${runId()}` });
  const link = await latestLink(phone, 'RESULT_READY', before);

  await page.goto(link);
  await expect(page).toHaveURL(/\/o$/);
  const codeBefore = await markMessages(phone);
  await page.getByRole('button', { name: 'Send me the code' }).click();
  await page.getByLabel(/6-digit code/).fill(await latestCode(phone, 'OTP', codeBefore));
  await page.getByRole('button', { name: 'Open my order' }).click();

  await expect(page.getByRole('heading', { name: 'Your results' })).toBeVisible();
  await rememberPatientSession(page);
  await expect(page.getByText('13.5791 g/dL')).toBeVisible();
  // B9 (API-4): HB under CBC is named by the API ("Haemoglobin" in every seed), never the bare code.
  await expect(page.locator('.result-value', { hasText: '13.5791 g/dL' })).toContainText('Haemoglobin');
  // B9 (UX-7): whose results — the first name and the last name's initial, the age band (age 51), the reference.
  const words = fullName.split(/\s+/);
  const header = page.getByRole('region', { name: 'Whose results these are' });
  await expect(header).toContainText(`${words[0]} ${words[words.length - 1]![0]}.`);
  await expect(header).toContainText('age 50-59');
  await expect(page.locator('p', { hasText: 'Still waiting for:' })).toContainText('HbA1c');
  await expect(page.getByText(/closes after 10 minutes without use/)).toBeVisible();
  await expectAxeClean(page);

  await page.getByRole('button', { name: 'Get the report PDF' }).click();
  const open = page.getByRole('link', { name: 'Open the PDF' });
  await expect(open).toHaveAttribute('rel', 'noopener noreferrer');
  const href = await open.getAttribute('href');
  expect(href).toMatch(/^\/api\/v1\/files\/onf_/);
  remember(href!.split('/').pop()!);
  const got = await page.request.get(href!);
  expect(got.status()).toBe(200);
  expect(sha(Buffer.from(await got.body()))).toBe(sha(pdf));

  const question = page.getByTestId('abha-question');
  await expect(question.getByRole('radio', { name: /Yes, add these results/ })).not.toBeChecked();
  await expect(question.getByRole('button', { name: 'Save my answer' })).toBeDisabled();
  await question.getByRole('radio', { name: /Yes, add these results/ }).check();
  await question.getByRole('button', { name: 'Save my answer' }).click();
  await expect(page.getByTestId('abha-message')).toContainText('when the connection is available');
  expect(await latestAnswer(orderId)).toBe('AGREED|ORDER_PHONE_LINK');

  await question.getByRole('radio', { name: 'No, do not add them' }).check();
  await question.getByRole('button', { name: 'Save my answer' }).click();
  await expect(page.getByTestId('abha-message')).toContainText('will not be added');
  expect(await latestAnswer(orderId)).toBe('DECLINED|ORDER_PHONE_LINK');

  // The clinic sees THAT the patient answered, never the answer.
  const seen = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}/abha`);
  expect(seen.patient_answered).toBe(true);
  expect(seen.decision ?? null).toBeNull();
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('onp')));
  expectCleanNavigations(page);
});
