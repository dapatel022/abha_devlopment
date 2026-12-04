/**
 * "Text me a new link" on a phone (plan WEB C1; backend B1b `renew`, B1c `find`):
 * 1. an order with a report; every link of it moved past its expiry as the owner → the old RESULT link's page says a
 *    newer link may have been sent and offers "Text me a new link" → a PATIENT_NEW_LINK text reaches the order's phone →
 *    that link opens the results; the stored link is marked `requested_by_patient`.
 * 2. `/o/new` with the order's phone and reference → a new link to that phone.
 * 3. `/o/new` with a wrong reference → the SAME page answer and no message.
 * Two orders: self links are 10 minutes apart per order (PATIENT_SELF_LINK_MIN_MINUTES), so steps 1 and 2 use one each.
 */
import { devices, expect, test } from '@playwright/test';
import { latestCode, latestLink, markMessages, messagesTo } from './support/captured';
import { expectCleanNavigations, watchNavigations } from './support/leaks';
import { apiAs, freshName, freshPhone, makeClinic, makeLab, ownerSql, rememberPatientSession, runId, teardown,
  testPdf, uploadReportFile, type TestClinic, type TestLab } from './support/world';

const PIXEL = devices['Pixel 7'];
test.use({ viewport: PIXEL.viewport, userAgent: PIXEL.userAgent, deviceScaleFactor: PIXEL.deviceScaleFactor,
  isMobile: PIXEL.isMobile, hasTouch: PIXEL.hasTouch });
test.describe.configure({ mode: 'serial' });

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
});
test.afterAll(async () => { await teardown(); });

const SENT = /If we can send a new link for this order, it is on its way/;

/** A clinic order at the lab with one report (its RESULT link texted). Returns its id, phone and reference. */
async function reportedOrder(label: string): Promise<{ orderId: string; phone: string; shortRef: string; resultLink: string }> {
  const phone = freshPhone();
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName(label), phone, age_years: 44, sex: 'MALE' },
    tests: ['CBC', 'HBA1C'], urgency: 'ROUTINE', doctor_id: clinic.adminDoctorId,
    lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-nl-${runId()}-${label.replace(/\W/g, '')}` });
  const orderId = String(order.id);
  for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/${step}`);
  const fileId = await uploadReportFile(lab, orderId, testPdf());
  const before = await markMessages(phone);
  await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${orderId}/reports`, { file_id: fileId, tests: ['CBC'],
    values: [{ test_code: 'HB', value_quantity: '13.2', unit: 'g/dL', reference_low: '12.0', reference_high: '15.5',
      flag: 'NORMAL' }] }, { 'Idempotency-Key': `web-e2e-nlr-${runId()}-${label.replace(/\W/g, '')}` });
  const resultLink = await latestLink(phone, 'RESULT_READY', before);
  const shortRef = String((await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${orderId}`)).short_ref);
  return { orderId, phone, shortRef, resultLink };
}

test('an expired RESULT link → "Text me a new link" → the new link opens the results', async ({ page }) => {
  watchNavigations(page);
  const o = await reportedOrder('Patient Renew');
  // Every link of the order past its expiry (renew sends nothing while any link of the order still opens).
  await ownerSql(`UPDATE patient_links SET expires_at = now() - interval '1 minute' WHERE order_id = '${o.orderId}'`);
  const before = await markMessages(o.phone);

  await page.goto(o.resultLink);
  await expect(page).toHaveURL(/\/o$/);
  await expect(page.getByRole('heading', { name: 'This link cannot be opened' })).toBeVisible();
  await expect(page.getByText('A newer link may have been sent to your phone — use the latest text.')).toBeVisible();
  await page.getByRole('button', { name: 'Text me a new link' }).click();
  await expect(page.getByText(SENT)).toBeVisible();

  const fresh = await latestLink(o.phone, 'PATIENT_NEW_LINK', before);
  expect(fresh).toMatch(/^\/o#onp_/);
  expect(await ownerSql(`SELECT purpose || '|' || requested_by_patient FROM patient_links WHERE order_id = '${o.orderId}' `
    + 'ORDER BY created_at DESC LIMIT 1')).toBe('RESULT|true');   // boolean || text is 'true' in PostgreSQL (first live run, D1)

  // The new text's link is opened as the SMS app opens it: a new tab. (In the SAME tab, `/o` → `/o#onp_…` changes only
  // the fragment — no page load, so the app never reads the new link: KNOWN-BUGS NB-034 (e), found by the first run.)
  expectCleanNavigations(page);
  const tab = await page.context().newPage();
  watchNavigations(tab);
  await tab.goto(fresh);
  const codeBefore = await markMessages(o.phone);
  await tab.getByRole('button', { name: 'Send me the code' }).click();
  await tab.getByLabel(/6-digit code/).fill(await latestCode(o.phone, 'OTP', codeBefore));
  await tab.getByRole('button', { name: 'Open my order' }).click();
  await expect(tab.getByRole('heading', { name: 'Your results' })).toBeVisible();
  await rememberPatientSession(tab);
  await expect(tab.locator('.result-value', { hasText: '13.2 g/dL' })).toContainText('Haemoglobin');
  expectCleanNavigations(tab);
  await tab.close();
});

test('/o/new with the phone and reference texts a link to that phone; a wrong reference sends nothing', async ({ page }) => {
  watchNavigations(page);
  const o = await reportedOrder('Patient Find');
  let before = await markMessages(o.phone);

  await page.goto('/o/new');
  await expect(page.getByRole('heading', { name: 'Get a new link to your order' })).toBeVisible();
  await page.getByLabel(/Mobile number the order was made for/).fill(o.phone.slice(3));
  await page.getByLabel(/^Order reference/).fill(`${o.shortRef.slice(0, 4)}-${o.shortRef.slice(4)}`);
  await page.getByRole('button', { name: 'Text me a new link' }).click();
  await expect(page.getByTestId('new-link-sent')).toBeVisible();
  const said = await page.getByTestId('new-link-sent').textContent();
  expect(await latestLink(o.phone, 'PATIENT_NEW_LINK', before)).toMatch(/^\/o#onp_/);

  // A wrong reference: the same answer on the page, and no message at all.
  before = await markMessages(o.phone);
  const wrong = `${o.shortRef[0]?.toLowerCase() === 'f' ? '0' : 'f'}${o.shortRef.slice(1)}`;
  await page.goto('/o/new');
  await page.getByLabel(/Mobile number the order was made for/).fill(o.phone.slice(3));
  await page.getByLabel(/^Order reference/).fill(wrong);
  await page.getByRole('button', { name: 'Text me a new link' }).click();
  await expect(page.getByTestId('new-link-sent')).toHaveText(said ?? '');
  // The route queues its text in the request's own transaction: a message would already be listed.
  expect((await messagesTo(o.phone, 20)).filter((r) => !before.has(r.id))).toEqual([]);
  expectCleanNavigations(page);
});
