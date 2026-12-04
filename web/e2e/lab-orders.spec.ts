/**
 * The lab's orders in the browser (plan WEB A15; orders-check.sh lab steps): a LAB_STAFF person accepts an order (the
 * full mobile appears only then), collects the sample, asks for a new sample with a reason; declines another with a
 * reason; gives a third back after accepting; and receives a "decide later" order at the counter with the patient's
 * code. Each read back through the CLINIC's API. Every patient-side step goes through the patient's own link (API).
 */
import { expect, test } from '@playwright/test';
import { latestCode, latestLink, markMessages } from './support/captured';
import { expectAxeClean, expectCleanNavigations, watchNavigations } from './support/leaks';
import { remember } from './support/secrets';
import { apiAs, call, freshName, freshPhone, makeClinic, makeLab, must, runId, signIn, teardown, type Json,
  type TestClinic, type TestLab } from './support/world';

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
});
test.afterAll(async () => { await teardown(); });

let n = 0;
async function orderAt(phone: string, mode: 'PATIENT_CHOSE_IN_CLINIC' | 'ASK_PATIENT' = 'PATIENT_CHOSE_IN_CLINIC'): Promise<string> {
  n += 1;
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Counter'), phone, age_years: 36, sex: 'FEMALE' },
    tests: ['CBC'], urgency: n === 1 ? 'URGENT' : 'ROUTINE', doctor_id: clinic.adminDoctorId,
    lab_choice: mode === 'ASK_PATIENT' ? { mode } : { mode, lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-lo-${runId()}-${n}` });
  return String(order.id);
}
const clinicView = (id: string) => apiAs(clinic).must(200, 'GET', `/api/v1/orders/${id}`);

/** The patient's own session on their ORDER link (as orders-check.sh `open_order`). */
async function patientSession(phone: string, before: Set<string>): Promise<string> {
  const link = await latestLink(phone, 'ORDER_LINK', before);
  const token = decodeURIComponent(link.split('#')[1] ?? '');
  remember(token);
  const codeBefore = await markMessages(phone);
  const sent = await must(202, 'POST', '/api/v1/patient-links/otp', 'none', { token });
  const code = await latestCode(phone, 'OTP', codeBefore);
  const session = await must(200, 'POST', '/api/v1/patient-links/verify', 'none', { token, challenge_id: sent.challenge_id, code });
  remember(String(session.access_token));
  return String(session.access_token);
}

test('accept, sample, new sample; decline; give back — read back by the clinic', async ({ page }) => {
  watchNavigations(page);
  const phone = freshPhone();
  const first = await orderAt(phone);
  const second = await orderAt(freshPhone());
  const third = await orderAt(freshPhone());

  await signIn(page, lab.staffPhone);
  await page.goto('/lab/orders');
  await expect(page.getByRole('table', { name: 'Orders sent to your lab, newest first' })).toBeVisible();
  await expectAxeClean(page);

  // ① accept → the full phone; sample collected; a new sample with a reason.
  await page.goto(`/lab/orders/${first}`);
  await expect(page.getByText('The full number is shown once your lab accepts the order.')).toBeVisible();
  await expect(page.getByTestId('lab-order-header')).toContainText('Urgent');
  await page.getByRole('button', { name: 'Accept the order' }).click();
  await expect(page.getByTestId('lab-order-facts')).toContainText(phone);
  remember(phone);
  await page.getByRole('button', { name: 'Sample collected' }).click();
  // Web review r2 (UX2-10): asked first, naming the patient and the order.
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, the sample is collected' }).click();
  await expect(page.getByRole('button', { name: 'In testing' })).toBeVisible();
  await page.getByRole('button', { name: 'A new sample is needed' }).click();
  const recollect = page.getByRole('dialog');
  await recollect.getByRole('combobox', { name: /Reason/ }).selectOption('SAMPLE_CLOTTED');
  await recollect.getByRole('button', { name: 'Ask for a new sample' }).click();
  await expect(page.getByTestId('lab-order-facts')).toContainText('1 of 3');
  let seen = await clinicView(first);
  expect(seen.status).toBe('ACCEPTED');
  expect((seen.sends as Json[])[0]?.recollection_reason).toBe('SAMPLE_CLOTTED');

  // ② decline with a reason.
  await page.goto(`/lab/orders/${second}`);
  await page.getByRole('button', { name: 'Decline the order' }).click();
  const decline = page.getByRole('dialog');
  await decline.getByRole('combobox', { name: /Reason/ }).selectOption('NO_CAPACITY');
  await decline.getByRole('button', { name: 'Decline it' }).click();
  await expect(page.getByText(/is no longer at your lab/)).toBeVisible();
  seen = await clinicView(second);
  expect(seen.status).toBe('AWAITING_PATIENT_CHOICE');
  expect((seen.sends as Json[])[0]?.decline_reason).toBe('NO_CAPACITY');

  // ③ accept, then give it back.
  await page.goto(`/lab/orders/${third}`);
  await page.getByRole('button', { name: 'Accept the order' }).click();
  await page.getByRole('button', { name: 'Give the order back' }).click();
  const release = page.getByRole('dialog');
  await release.getByRole('combobox', { name: /Reason/ }).selectOption('PATIENT_DID_NOT_ATTEND');
  await release.getByRole('button', { name: 'Give it back' }).click();
  await expect(page.getByText(/is no longer at your lab/)).toBeVisible();
  seen = await clinicView(third);
  expect(seen.status).toBe('AWAITING_PATIENT_CHOICE');
  expect((seen.sends as Json[])[0]?.release_reason).toBe('PATIENT_DID_NOT_ATTEND');
  expectCleanNavigations(page);
});

test('the counter: a "decide later" code and the patient\'s confirmation code', async ({ page }) => {
  const phone = freshPhone();
  const before = await markMessages(phone);
  const orderId = await orderAt(phone, 'ASK_PATIENT');
  const patient = await patientSession(phone, before);
  const later = await call('POST', '/api/v1/patient/order/decide-later', 'none', undefined, { 'X-Patient-Token': patient });
  expect(later.status).toBe(200);
  const code = String(later.body.order_code);
  remember(code);
  remember(code.replace('-', ''));

  await signIn(page, lab.staffPhone);
  await page.goto('/lab/counter');
  await page.getByLabel(/Code from the patient/).fill(code.toLowerCase());
  const otpBefore = await markMessages(phone);
  await page.getByRole('button', { name: 'Text the patient the confirmation code' }).click();
  await expect(page.getByText(/A 6-digit code was texted to/)).toBeVisible();
  await page.getByLabel(/6-digit confirmation code/).fill(await latestCode(phone, 'OTP', otpBefore));
  await page.getByRole('button', { name: 'Receive the order' }).click();
  await page.waitForURL(`**/lab/orders/${orderId}`);
  await expect(page.getByRole('button', { name: 'Accept the order' })).toBeVisible();
  const seen = await clinicView(orderId);
  expect([seen.status, seen.choice_mode, seen.chosen_by]).toEqual(['SENT', 'PATIENT_CODE_AT_LAB', 'PATIENT_AT_LAB_WITH_CODE']);
});
