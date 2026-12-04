/**
 * Family orders in the browser (plan WEB D1 Step 2; family-check.sh J-1, J-4, the no-doctor critical steps):
 *  1. an adult relative's own link page: who ordered and on what basis, in the API's words (never "you ordered", never
 *     "your clinic") — B2's `ordered_by_text`, `consent_basis_text`, `ask_about_text`;
 *  2. the family app's CANCEL at its text budget for a phone (APP_TEXTS_PER_PHONE_PER_DAY=6 in web-e2e.sh) goes through
 *     without a text (TEXT_SUPPRESSED, J-1) and the holder's open page says "cancelled" after a reload;
 *  3. a critical result on a family order (no doctor): the lab page says to phone the PATIENT; the operator's
 *     critical-alerts page lists it as NO_DOCTOR once nobody acknowledged it in the shortened window
 *     (CRITICAL_ESCALATE_AFTER_MINUTES=0.5); the lab records "Patient contacted" → closed, off the operator's list.
 */
import { expect, test } from '@playwright/test';
import { latestLink, markMessages, messagesTo } from './support/captured';
import { expectAxeClean, expectCleanNavigations, expectNoPatientDataInBrowser, watchNavigations } from './support/leaks';
import { remember, remembered } from './support/secrets';
import { appAs, asOperatorPerson, apiAs, call, familyOrderBody, freshName, freshPhone, makeLab, makePhrApp,
  openPatientLink, ownerSql, patientTokenOf, runId, signIn, teardown, testPdf, uploadReportFile, waitUntil,
  type TestLab } from './support/world';

test.describe.configure({ mode: 'serial' });

let lab: TestLab;
let app: { id: string; name: string };
test.beforeAll(async () => {
  lab = await makeLab();
  app = await makePhrApp();
});
test.afterAll(async () => { await teardown(); });

let n = 0;
function account(): string {
  n += 1;
  const ref = `web-e2e-fam-${runId()}-${n}`;
  remember(ref);
  return ref;
}

test('1. an adult relative\'s link page: who ordered and on what basis, in the API\'s words', async ({ page }) => {
  watchNavigations(page);
  const phone = freshPhone();
  const before = await markMessages(phone);
  await appAs(app).must(201, 'POST', '/api/v1/orders', familyOrderBody({ phone, name: freshName('Family Parent'),
    ref: `web-parent-${runId()}`, account: account(), relationship: 'PARENT', basis: 'ADULT_PATIENT_AGREED', age: 70,
    mode: 'ASK_PATIENT', tests: ['CBC'] }), { 'Idempotency-Key': `web-e2e-famrel-${runId()}` });
  await openPatientLink(page, await latestLink(phone, 'ORDER_LINK', before), phone);

  const said = await call('GET', '/api/v1/patient/order', 'none', undefined, { 'X-Patient-Token': await patientTokenOf(page) });
  expect(said.status).toBe(200);
  expect(said.body.for_adult_relative).toBe(true);
  // The API's sentences, shown as sent (plan W rule: never re-worded on the client).
  expect(said.body.ordered_by_text).toBe(`Ordered for you by a family member through ${app.name}`);
  expect(said.body.consent_basis_text).toBe(`A family member placed this order for you through ${app.name} and said that `
    + 'you agreed to these tests.');
  await expect(page.getByText(String(said.body.ordered_by_text)).first()).toBeVisible();
  await expect(page.getByText(String(said.body.consent_basis_text)).first()).toBeVisible();
  await expect(page.getByText(`Ask ${String(said.body.ask_about_text)}.`, { exact: false }).first()).toBeVisible();
  const main = await page.locator('main').innerText();
  expect(main).not.toMatch(/You placed this order|the app you ordered through|Ordered by /);
  await expectAxeClean(page);
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('onp')));
  expectCleanNavigations(page);
});

test('2. the app\'s cancel at its text budget goes through without a text; the holder\'s page says cancelled', async ({ page }) => {
  watchNavigations(page);
  const phone = freshPhone();
  const textsNotOtp = async () => (await messagesTo(phone, 100)).filter((m) => m.template !== 'OTP').length;
  // Six texts caused by the app's own actions to this phone (family-check.sh H-4): order, 2 resends, order, resend,
  // cancel. Each order is an account's SELF (one SELF per account — H-2).
  let before = await markMessages(phone);
  const first = await appAs(app).must(201, 'POST', '/api/v1/orders', familyOrderBody({ phone, name: freshName('Family Budget'),
    ref: `web-bb1-${runId()}`, account: account(), relationship: 'SELF', basis: 'SELF', age: 39, mode: 'ASK_PATIENT',
    tests: ['CBC'] }), { 'Idempotency-Key': `web-e2e-bb1-${runId()}` });
  await latestLink(phone, 'ORDER_LINK', before);
  // Each resend REPLACES the order's link (one live link per order), so the holder opens the newest one (first live
  // run, D1: a page opened on the first link was "This link cannot be opened" after the resends).
  await appAs(app).must(202, 'POST', `/api/v1/orders/${String(first.id)}/resend-link`, {});
  before = await markMessages(phone);
  await appAs(app).must(202, 'POST', `/api/v1/orders/${String(first.id)}/resend-link`, {});
  const link = await latestLink(phone, 'ORDER_LINK', before);
  await openPatientLink(page, link, phone);        // the codes the holder asks for never count (J-1)
  await expect(page.getByTestId('patient-status')).toHaveText('Waiting for you to choose a lab');
  const second = await appAs(app).must(201, 'POST', '/api/v1/orders', familyOrderBody({ phone, name: freshName('Family Budget'),
    ref: `web-bb2-${runId()}`, account: account(), relationship: 'SELF', basis: 'SELF', age: 39, mode: 'ASK_PATIENT',
    tests: ['CBC'] }), { 'Idempotency-Key': `web-e2e-bb2-${runId()}` });
  await appAs(app).must(202, 'POST', `/api/v1/orders/${String(second.id)}/resend-link`, {});
  await appAs(app).must(200, 'POST', `/api/v1/orders/${String(second.id)}/cancel`, {});
  await waitUntil('six texts to the phone', 60, async () => (await textsNotOtp()) === 6);
  // At the budget: another resend is refused …
  const refused = await appAs(app).call('POST', `/api/v1/orders/${String(first.id)}/resend-link`, {});
  expect([refused.status, refused.body.detail?.code]).toEqual([429, 'TOO_MANY_TEXTS_FOR_PHONE']);
  // … but the cancel goes through, without a text (J-1).
  before = await markMessages(phone);
  const cancelled = await appAs(app).must(200, 'POST', `/api/v1/orders/${String(first.id)}/cancel`, {});
  expect(cancelled.status).toBe('CANCELLED');
  expect(await ownerSql(`SELECT kind || '|' || reason FROM order_events WHERE order_id = '${String(first.id)}' ORDER BY seq DESC LIMIT 1`))
    .toBe('TEXT_SUPPRESSED|APP_TEXT_BUDGET');

  await page.reload();
  await expect(page.getByRole('heading', { name: 'This order was cancelled' })).toBeVisible();
  await expectAxeClean(page);
  // Still six: nothing new was texted for the cancel (checked after the page's own reads).
  expect(await textsNotOtp()).toBe(6);
  expect((await messagesTo(phone, 20)).filter((m) => !before.has(m.id) && m.template !== 'OTP')).toEqual([]);
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('onp')));
  expectCleanNavigations(page);
});

test('3. a critical result with no doctor: the lab phones the patient; the operator lists NO_DOCTOR; closed by the lab', async ({ page }) => {
  test.setTimeout(300_000);
  watchNavigations(page);
  const phone = freshPhone();
  const order = await appAs(app).must(201, 'POST', '/api/v1/orders', familyOrderBody({ phone, name: freshName('Family Critical'),
    ref: `web-crit-${runId()}`, account: account(), relationship: 'SELF', basis: 'SELF', age: 44, mode: 'CHOSEN_IN_APP',
    labId: lab.id, tests: ['CBC'] }), { 'Idempotency-Key': `web-e2e-famcrit-${runId()}` });
  const orderId = String(order.id);
  for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/${step}`);
  await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${orderId}/reports`, {
    file_id: await uploadReportFile(lab, orderId, testPdf()), tests: ['CBC'], critical: true,
    values: [{ test_code: 'HB', value_quantity: '5.2', unit: 'g/dL', reference_low: '12.0', reference_high: '15.5',
      flag: 'CRITICAL_LOW' }] }, { 'Idempotency-Key': `web-e2e-famcrit-rep-${runId()}` });
  const raisedAt = Date.now();

  // The lab's page: no doctor — phone the PATIENT (with the app's name), and the alert box says so.
  await signIn(page, lab.staffPhone);
  await page.goto(`/lab/orders/${orderId}`);
  await expect(page.getByText(`No doctor: this order came from the family app ${app.name}.`, { exact: false })).toBeVisible();
  const box = page.getByTestId('lab-alert');
  await expect(box).toContainText('This order has NO doctor (ordered through a family app). Phone the PATIENT now');
  await expectAxeClean(page);

  // Nobody acknowledged it in the shortened window: the operator's list shows it as a no-doctor alert.
  const op = await page.context().newPage();
  watchNavigations(op);
  await asOperatorPerson(op);
  await op.goto('/operator/critical-alerts');
  const row = op.locator('tr', { hasText: orderId });
  await waitUntil('the operator lists the alert', 150, async () => {
    if (await row.count() > 0) return true;
    await op.getByRole('button', { name: 'Refresh' }).click().catch(() => op.reload());
    await op.waitForTimeout(3000);
    return false;
  }, 0);
  expect(Date.now() - raisedAt).toBeGreaterThanOrEqual(30_000);
  await expect(row).toContainText('No doctor (a family app\'s order)');
  await expectAxeClean(op);

  // The lab phoned the patient and records it (asked first).
  await page.reload();
  await page.getByTestId('lab-alert').getByRole('button', { name: 'Patient contacted' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, we spoke to the patient' }).click();
  await expect(page.getByTestId('lab-alert')).toContainText('Acknowledged by your lab (patient contacted) at');
  expect(await ownerSql(`SELECT count(*) FROM critical_alerts WHERE order_id = '${orderId}' AND acknowledged_at IS NOT NULL`))
    .toBe('1');
  await op.reload();
  await expect(op.getByRole('heading', { level: 1 })).toBeVisible();
  await waitUntil('the operator page has read the list', 30, async () => (await op.getByText('Loading…').count()) === 0);
  await expect(op.locator('tr', { hasText: orderId })).toHaveCount(0);
  expectCleanNavigations(page);
  expectCleanNavigations(op);
  await op.close();
});
