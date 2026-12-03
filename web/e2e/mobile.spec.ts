/**
 * The patient's pages on a slow phone (plan WEB D1 Step 4; Global Constraints "Phones"): the `mobile` project (360×640,
 * a touch phone), Chrome DevTools Protocol "Slow 3G" (DevTools' preset: 2 000 ms latency, 50 000 bytes/s down and up)
 * and a 4× CPU slowdown. The texted link → the "send me the code" step is visible within 20 s; no page of the flow
 * scrolls sideways (`scrollWidth ≤ 360`); the whole choice flow completes and is read back through the clinic's API.
 * The measured times are printed (no patient data) for the owner note.
 */
import { expect, test, type Page } from '@playwright/test';
import { latestCode, latestLink, markMessages } from './support/captured';
import { expectCleanNavigations, expectNoPatientDataInBrowser, watchNavigations } from './support/leaks';
import { remembered } from './support/secrets';
import { apiAs, freshName, freshPhone, makeClinic, makeLab, rememberPatientSession, runId, teardown,
  type TestClinic, type TestLab } from './support/world';

const WIDTH = 360;
/** Chrome DevTools' "Slow 3G" preset (front_end/core/sdk/NetworkManager.ts): 500 kbit/s × 0.8, 400 ms × 5. */
const SLOW_3G = { offline: false, latency: 2000, downloadThroughput: 50_000, uploadThroughput: 50_000 };

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
});
test.afterAll(async () => { await teardown(); });

async function noSidewaysScroll(page: Page, where: string): Promise<void> {
  const width = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(width, `scrollWidth on ${where}`).toBeLessThanOrEqual(WIDTH);
}

test('a slow phone: the link, the code, a lab chosen — no sideways scrolling', async ({ page }) => {
  test.setTimeout(360_000);
  expect(page.viewportSize()).toEqual({ width: WIDTH, height: 640 });
  watchNavigations(page);
  const phone = freshPhone();
  const before = await markMessages(phone);
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Phone'), phone, age_years: 29, sex: 'FEMALE' }, tests: ['CBC', 'HBA1C'],
    urgency: 'ROUTINE', doctor_id: clinic.adminDoctorId, lab_choice: { mode: 'ASK_PATIENT' },
  }, { 'Idempotency-Key': `web-e2e-mobile-${runId()}` });
  const link = await latestLink(phone, 'ORDER_LINK', before);

  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Network.enable');
  await cdp.send('Network.emulateNetworkConditions', SLOW_3G);
  await cdp.send('Emulation.setCPUThrottlingRate', { rate: 4 });

  const t0 = Date.now();
  await page.goto(link, { waitUntil: 'commit' });
  await expect(page.getByRole('button', { name: 'Send me the code' })).toBeVisible({ timeout: 20_000 });
  const firstStep = (Date.now() - t0) / 1000;
  console.log(`mobile: the code step was visible ${firstStep.toFixed(1)} s after opening the link (Slow 3G, 4× CPU)`);
  await noSidewaysScroll(page, 'the link page');

  const codeBefore = await markMessages(phone);
  let t = Date.now();
  await page.getByRole('button', { name: 'Send me the code' }).click();
  await expect(page.getByLabel(/6-digit code/)).toBeVisible({ timeout: 30_000 });
  console.log(`mobile: the code box ${((Date.now() - t) / 1000).toFixed(1)} s after "Send me the code"`);
  await noSidewaysScroll(page, 'the code page');
  await page.getByLabel(/6-digit code/).fill(await latestCode(phone, 'OTP', codeBefore));
  t = Date.now();
  await page.getByRole('button', { name: 'Open my order' }).click();
  await expect(page.getByTestId('patient-status')).toHaveText('Waiting for you to choose a lab', { timeout: 30_000 });
  console.log(`mobile: the order page ${((Date.now() - t) / 1000).toFixed(1)} s after "Open my order"`);
  await rememberPatientSession(page);
  await noSidewaysScroll(page, 'the order page');

  await page.getByLabel(/Your pincode/).fill(lab.pincode);
  await page.getByLabel(/Part of the lab's name/).fill(lab.name.replace(/[-\s]+TEST ONLY$/, ''));
  t = Date.now();
  await page.getByRole('button', { name: 'Show labs' }).click();
  const choose = page.getByRole('button', { name: `Choose ${lab.name}` });
  await expect(choose).toBeVisible({ timeout: 30_000 });
  console.log(`mobile: the lab list ${((Date.now() - t) / 1000).toFixed(1)} s after "Show labs"`);
  await noSidewaysScroll(page, 'the lab list');
  await choose.click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await noSidewaysScroll(page, 'the confirmation');
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, send it' }).click();
  await expect(page.getByTestId('patient-status')).toHaveText(/Sent to the lab/, { timeout: 30_000 });
  await noSidewaysScroll(page, 'the sent page');

  await cdp.send('Emulation.setCPUThrottlingRate', { rate: 1 });
  await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  const seen = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${String(order.id)}`);
  expect([seen.status, seen.chosen_by, seen.lab?.id]).toEqual(['SENT', 'PATIENT', lab.id]);
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('onp')));
  expectCleanNavigations(page);
});
