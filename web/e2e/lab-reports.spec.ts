/**
 * The lab's changes to its reports in the browser (plan WEB A17; results-check.sh rounds 2–3): a correction with a
 * reason and a new PDF, then its withdrawal as the wrong file (the earlier version becomes current again), a pending
 * test marked not performed — each read back through the CLINIC's API (a withdrawn report is a marker only: no file,
 * no values) and the PATIENT's view (a withdrawn report is not there at all).
 */
import { expect, test } from '@playwright/test';
import { latestCode, latestPatientLink, markMessages } from './support/captured';
import { expectAxeClean, expectCleanNavigations, watchNavigations } from './support/leaks';
import { remember } from './support/secrets';
import { apiAs, call, freshName, freshPhone, makeClinic, makeLab, must, runId, signIn, teardown, testPdf,
  uploadReportFile, type Json, type TestClinic, type TestLab } from './support/world';

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
});
test.afterAll(async () => { await teardown(); });

/** The patient's own view of the results, through the RESULT link's code (as results-check.sh does). */
async function patientResults(phone: string, before: Set<string>): Promise<Json> {
  // The order's LIVE link: corrections and withdrawals text newer links that replace the first results link (D1).
  const link = await latestPatientLink(phone, before);
  const token = decodeURIComponent(link.split('#')[1] ?? '');
  remember(token);
  const codeBefore = await markMessages(phone);
  const sent = await must(202, 'POST', '/api/v1/patient-links/otp', 'none', { token });
  const code = await latestCode(phone, 'OTP', codeBefore);
  const session = await must(200, 'POST', '/api/v1/patient-links/verify', 'none',
    { token, challenge_id: sent.challenge_id, code });
  remember(String(session.access_token));
  const answer = await call('GET', '/api/v1/patient/order/results', 'none', undefined,
    { 'X-Patient-Token': String(session.access_token) });
  expect(answer.status).toBe(200);
  return answer.body;
}

test('correct, withdraw the correction, mark a test not performed — read back by the clinic and the patient', async ({ page }) => {
  watchNavigations(page);
  const phone = freshPhone();
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Reports'), phone, age_years: 47, sex: 'MALE' },
    tests: ['CBC', 'HBA1C'], urgency: 'ROUTINE', doctor_id: clinic.adminDoctorId,
    lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-lr-${runId()}` });
  const orderId = String(order.id);
  for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/${step}`);
  const fileId = await uploadReportFile(lab, orderId, testPdf());
  const textsBefore = await markMessages(phone);
  const v1 = await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${orderId}/reports`, { file_id: fileId, tests: ['CBC'],
    values: [{ test_code: 'HB', value_quantity: '1.35', unit: 'g/dL', flag: 'LOW' }] },
  { 'Idempotency-Key': `web-e2e-lr-rep-${runId()}` });

  await signIn(page, lab.adminPhone);
  await page.goto(`/lab/orders/${orderId}`);
  await expect(page.getByTestId('report-1')).toBeVisible();

  // 1. A correction in the browser: a new PDF and a reason from the list.
  await page.getByRole('button', { name: 'Correct report version 1' }).click();
  const form = page.getByRole('form', { name: 'Correct report version 1' });
  await form.getByLabel('Report PDF').setInputFiles({ name: 'corrected.pdf', mimeType: 'application/pdf', buffer: testPdf() });
  await form.getByRole('button', { name: 'Upload the PDF' }).click();
  await expect(form.getByText(/Uploaded: corrected.pdf/)).toBeVisible();
  await form.getByRole('combobox', { name: /Why is it corrected/ }).selectOption('TRANSCRIPTION_ERROR');
  // Web review r2 (Z-6): the earlier values are filled in (editable); critical is a yes/no with no default.
  await expect(form.getByRole('group', { name: 'Value 1' }).getByLabel(/Number, exactly as printed/)).toHaveValue('1.35');
  await form.getByRole('radio', { name: /No critical result/ }).check();
  await form.getByRole('button', { name: 'Send the correction' }).click();
  // Web review r3 (AA-4): the correction confirms its target — the patient, the order and the version it replaces.
  const confirm = page.getByRole('dialog', { name: /^Send the correction for .+, order [0-9A-F]{4}-[0-9A-F]{4}, replacing report version 1\?$/ });
  await expect(confirm).toContainText('corrected.pdf');
  await confirm.getByRole('button', { name: 'Yes, send the correction' }).click();
  await expect(page.getByTestId('report-2')).toBeVisible();
  let clinicView = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}/results`);
  const byVersion = (v: number) => (clinicView.reports as Json[]).find((r) => r.version === v) as Json;
  expect(byVersion(1).status).toBe('SUPERSEDED');
  expect(byVersion(2).status).toBe('CURRENT');
  expect(byVersion(2).correction_reason).toBe('TRANSCRIPTION_ERROR');
  expect((byVersion(2).values as Json[]).map((v) => [v.test_code, v.value_quantity, v.flag])).toEqual([['HB', '1.35', 'LOW']]);
  await expectAxeClean(page);

  // 2. Withdraw the correction as the wrong file: version 1 is current again; the clinic sees v2 as a marker only.
  await page.getByRole('button', { name: 'Withdraw report version 2' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('radio', { name: /The wrong PDF was attached/ }).check();
  await dialog.getByRole('button', { name: 'Withdraw the report' }).click();
  await expect(page.getByTestId('report-2')).toContainText('Withdrawn');
  clinicView = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}/results`);
  expect(byVersion(2).status).toBe('WITHDRAWN');
  expect(byVersion(2).file_id).toBeNull();
  expect(byVersion(2).values).toEqual([]);
  expect(byVersion(1).status).toBe('CURRENT');

  // 3. The pending test HbA1c marked not performed.
  await page.getByRole('button', { name: /Mark HbA1c .* as not performed/ }).click();
  const np = page.getByRole('dialog');
  await np.getByRole('radio', { name: 'The sample was not suitable' }).check();
  await np.getByRole('button', { name: 'Mark it not performed' }).click();
  await expect(page.getByText(/HbA1c .*: The sample was not suitable/)).toBeVisible();
  const stored = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}/results`);
  expect((stored.tests_not_performed as Json[]).map((t) => [t.code, t.reason])).toEqual([['HBA1C', 'SAMPLE_UNSUITABLE']]);

  // The patient sees version 1 only — never the withdrawn correction.
  const mine = await patientResults(phone, textsBefore);
  expect((mine.reports as Json[]).map((r) => r.id)).toEqual([v1.id]);
  expect(mine.tests_not_performed).toEqual(['HBA1C']);
  expectCleanNavigations(page);
});
