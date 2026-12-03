/**
 * Background banners and the idle limits (plan WEB C2; backend B3 counts, B4 server idle):
 * 1. a critical value reported through the API → the doctor's open Orders page shows the banner within 70 s (the
 *    60-second count poll), linking to the critical orders; then the session's `last_seen_at` is moved back 31 minutes
 *    as the owner while only the background polls run → the next poll lands on sign-in ("ended on the server"), no
 *    patient data left in the browser, and the token is refused (401);
 * 2. with `page.clock` (no real waiting) the browser's 15-minute idle limit signs out although the banner keeps polling;
 * 3. activity every minute for 35 simulated minutes keeps the session (the keep-alive, A6) — and the server agrees.
 */
import { expect, test } from '@playwright/test';
import { idleFor, installClock, serverLastSeenAgo, sessionTokenOf } from './support/clock';
import { expectAxeClean, expectNoPatientDataInBrowser } from './support/leaks';
import { remembered } from './support/secrets';
import { apiAs, freshName, freshPhone, makeClinic, makeLab, runId, sessionCaller, signIn, teardown, testPdf,
  uploadReportFile, type TestClinic, type TestLab } from './support/world';

test.describe.configure({ mode: 'serial' });

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
});
test.afterAll(async () => { await teardown(); });

test('a critical result brings the banner; a server-ended session lands on sign-in', async ({ page }) => {
  test.setTimeout(240_000);
  await signIn(page, clinic.adminPhone);
  await page.goto('/orders');
  await expect(page.getByRole('heading', { level: 1, name: 'Orders' })).toBeVisible();

  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Banner'), phone: freshPhone(), age_years: 58, sex: 'MALE' },
    tests: ['CBC'], urgency: 'URGENT', doctor_id: clinic.adminDoctorId,
    lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-ab-${runId()}` });
  const orderId = String(order.id);
  for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/${step}`);
  await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${orderId}/reports`, {
    file_id: await uploadReportFile(lab, orderId, testPdf()), tests: ['CBC'], critical: true,
    values: [{ test_code: 'HB', value_quantity: '5.0', unit: 'g/dL', reference_low: '12.0', reference_high: '15.5',
      flag: 'CRITICAL_LOW' }] }, { 'Idempotency-Key': `web-e2e-ab-r-${runId()}` });

  const banner = page.getByRole('region', { name: 'Alerts' });
  await expect(banner).toContainText(/\d+ critical results? not acknowledged/, { timeout: 70_000 });
  await expect(banner.getByRole('link', { name: 'Show the orders with a critical result' }))
    .toHaveAttribute('href', '/orders?critical=1');
  await expectAxeClean(page);

  // B4: only background polls from here — the server's idle limit is reached (moved, never waited).
  const token = await sessionTokenOf(page);
  expect(await serverLastSeenAgo(token, 31)).toBe('1');
  await page.waitForURL(/\/sign-in\?.*why=ended/, { timeout: 70_000 });
  await expect(page.getByText(/Your session ended on the server/)).toBeVisible();
  await expect(page.getByRole('region', { name: 'Alerts' })).toHaveCount(0);
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('ons_')));
  await sessionCaller(token).must(401, 'GET', '/api/v1/auth/me');
});

test('the browser idle limit signs out while the banner keeps polling (page.clock)', async ({ page }) => {
  await installClock(page);
  await signIn(page, clinic.staffPhone);
  await page.goto('/orders');
  await expect(page.getByRole('heading', { level: 1, name: 'Orders' })).toBeVisible();
  await idleFor(page, 14);
  await expect(page.getByRole('alertdialog')).toBeVisible();
  await idleFor(page, 2);
  await page.waitForURL(/\/sign-in\?.*why=idle/);
  await expect(page.getByText(/signed out after 15 minutes without activity/)).toBeVisible();
});

test('activity every minute for 35 simulated minutes keeps the session (keep-alive)', async ({ page }) => {
  await installClock(page);
  await signIn(page, clinic.doctorPhone);
  await page.goto('/orders');
  await expect(page.getByRole('heading', { level: 1, name: 'Orders' })).toBeVisible();
  const keepAlives: string[] = [];
  page.on('request', (r) => { if (new URL(r.url()).pathname === '/api/v1/auth/me') keepAlives.push(r.url()); });
  for (let minute = 0; minute < 35; minute += 1) {
    await page.keyboard.press('Shift');
    await idleFor(page, 1);
  }
  await expect(page).toHaveURL(/\/orders/);
  await expect(page.getByRole('heading', { level: 1, name: 'Orders' })).toBeVisible();
  expect(keepAlives.length).toBeGreaterThanOrEqual(6);   // at most one per 5 minutes of activity: 35 / 5 = 7
  await sessionCaller(await sessionTokenOf(page)).must(200, 'GET', '/api/v1/auth/me');
});
