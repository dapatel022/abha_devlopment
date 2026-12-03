/**
 * The patient's link pages on a phone (plan WEB A20; orders-check.sh ②b and ③, family-check.sh's 410 step): the link
 * from the captured text, the code, a reload in the middle (a phone discarding the tab while the patient reads the
 * SMS), a lab chosen — read back through the clinic's API as SENT with `chosen_by` PATIENT; a doctor's suggestion
 * agreed by the patient; and a family app's cancel seen on the holder's page as "cancelled".
 */
import { devices, expect, test, type Page } from '@playwright/test';
import { latestCode, latestLink, markMessages } from './support/captured';
import { expectAxeClean, expectCleanNavigations, expectNoPatientDataInBrowser, watchNavigations } from './support/leaks';
import { remember, remembered } from './support/secrets';
import { apiAs, appAs, familyOrderBody, freshName, freshPhone, makeClinic, makeLab, makePhrApp, runId, teardown,
  rememberPatientSession, type TestClinic, type TestLab } from './support/world';

const PIXEL = devices['Pixel 7'];
test.use({ viewport: PIXEL.viewport, userAgent: PIXEL.userAgent, deviceScaleFactor: PIXEL.deviceScaleFactor,
  isMobile: PIXEL.isMobile, hasTouch: PIXEL.hasTouch });
test.describe.configure({ mode: 'serial' });

let clinic: TestClinic;
let lab: TestLab;
let app: { id: string; name: string };
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
  app = await makePhrApp();
});
test.afterAll(async () => { await teardown(); });

async function clinicOrder(phone: string, choice: Record<string, unknown>): Promise<string> {
  const before = await markMessages(phone);
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Link'), phone, age_years: 38, sex: 'FEMALE' }, tests: ['CBC', 'HBA1C'],
    urgency: 'ROUTINE', doctor_id: clinic.adminDoctorId, lab_choice: choice,
  }, { 'Idempotency-Key': `web-e2e-pc-${runId()}-${phone.slice(-6)}` });
  const link = await latestLink(phone, 'ORDER_LINK', before);
  expect(link).toMatch(/^\/o#onp_/);
  return `${String(order.id)}|${link}`;
}

/** Link → code (with a reload between the text and the code) → the order page. */
async function openByCode(page: Page, link: string, phone: string) {
  await page.goto(link);
  await expect(page).toHaveURL(/\/o$/);
  await expect(page.getByText(/we send a 6-digit code to/)).toBeVisible();
  const before = await markMessages(phone);
  await page.getByRole('button', { name: 'Send me the code' }).click();
  await expect(page.getByLabel(/6-digit code/)).toBeVisible();
  const code = await latestCode(phone, 'OTP', before);
  await page.reload();   // the phone dropped the tab while the patient read the text
  await expect(page.getByLabel(/6-digit code/)).toBeVisible();
  await page.getByLabel(/6-digit code/).fill(code);
  await page.getByRole('button', { name: 'Open my order' }).click();
  await expect(page.getByText('Order reference:')).toBeVisible();
  await rememberPatientSession(page);
}

test('③ asked to choose: the patient chooses a lab by link and code, on a phone', async ({ page }) => {
  watchNavigations(page);
  const phone = freshPhone();
  const [orderId, link] = (await clinicOrder(phone, { mode: 'ASK_PATIENT' })).split('|') as [string, string];
  await openByCode(page, link, phone);
  await expect(page.getByTestId('patient-status')).toHaveText('Waiting for you to choose a lab');
  await page.getByLabel(/Your pincode/).fill(lab.pincode);
  const short = lab.name.replace(/[-\s]+TEST ONLY$/, '');
  await page.getByLabel(/Part of the lab's name/).fill(short);
  await page.getByRole('button', { name: 'Show labs' }).click();
  await expect(page.getByText(/The name was searched only among labs within/)).toBeVisible();
  await expectAxeClean(page);
  await page.getByRole('button', { name: `Choose ${lab.name}` }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, send it' }).click();
  await expect(page.getByTestId('patient-status')).toHaveText(/Sent to the lab/);
  // Said where the patient is looking; the list is gone until "Choose another lab" (web review r1, Y-8).
  await expect(page.getByText(`Your test will be done at ${lab.name}.`)).toBeVisible();
  await expect(page.getByRole('button', { name: `Choose ${lab.name}` })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(PIXEL.viewport.width);

  const order = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}`);
  expect(order.status).toBe('SENT');
  expect(order.chosen_by).toBe('PATIENT');
  expect(order.lab.id).toBe(lab.id);
  expect(order.sends[0].evidence).toBe('PATIENT_LINK_OTP');
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('onp')));
  expectCleanNavigations(page);
});

test('②b the doctor suggests a lab and the patient agrees by link', async ({ page }) => {
  const phone = freshPhone();
  const [orderId, link] = (await clinicOrder(phone, { mode: 'DOCTOR_PRESELECTED', lab_id: lab.id })).split('|') as [string, string];
  await openByCode(page, link, phone);
  await expect(page.getByTestId('patient-status')).toHaveText('Waiting for you to confirm the lab');
  await expect(page.getByRole('heading', { name: /suggests/ })).toBeVisible();
  await page.getByRole('button', { name: 'Yes, use this lab' }).click();
  await expect(page.getByTestId('patient-status')).toHaveText(/Sent to the lab/);
  const order = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}`);
  expect(order.status).toBe('SENT');
  expect(order.chosen_by).toBe('DOCTOR_WITH_PATIENT_AGREEMENT');
});

test('a family app cancels while the holder has the page open → "cancelled"', async ({ page }) => {
  const phone = freshPhone();
  const account = `web-e2e-acct-${runId()}`;
  remember(account);
  const before = await markMessages(phone);
  const order = await appAs(app).must(201, 'POST', '/api/v1/orders', familyOrderBody({ phone, name: freshName('Family Self'),
    ref: `web-self-${runId()}`, account, relationship: 'SELF', basis: 'SELF', age: 41, mode: 'ASK_PATIENT' }),
  { 'Idempotency-Key': `web-e2e-fam-${runId()}` });
  const link = await latestLink(phone, 'ORDER_LINK', before);
  await openByCode(page, link, phone);
  await expect(page.getByText(`Ordered through ${app.name}`)).toBeVisible();
  await appAs(app).must(200, 'POST', `/api/v1/orders/${String(order.id)}/cancel`, {});
  await page.reload();
  await expect(page.getByRole('heading', { name: 'This order was cancelled' })).toBeVisible();
  await expectAxeClean(page);
});
