/**
 * Accessibility crawl (plan WEB D1 Step 5): EVERY route of the router table (`PAGES` in src/auth/roles.ts — the same
 * table the menu and the guard read, so a new page is crawled without editing this file), opened as each role that may
 * open it, plus each role's account page, start page, one page of another role (the refusal) and an unknown address;
 * then the patient's and the public pages in each state. Each page is axe-checked against WCAG 2.2 A/AA: 0 serious or
 * critical violations. Every allowed route must also render its own page — not the error page, not the role refusal.
 * Every violation is collected (role, path, rule, element) and reported together at the end.
 */
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Browser, type Page } from '@playwright/test';
import { PAGES, type Role } from '../src/auth/roles';
import { latestCode, latestLink, markMessages } from './support/captured';
import { expectCleanNavigations, expectNoPatientDataInBrowser, watchNavigations } from './support/leaks';
import { remembered } from './support/secrets';
import { apiAs, asOperatorPerson, freshName, freshPhone, makeClinic, makeLab, rememberPatientSession, runId, signIn,
  teardown, testPdf, uploadReportFile, type TestClinic, type TestLab } from './support/world';

test.describe.configure({ mode: 'serial' });

const ROLES: readonly Role[] = ['CLINIC_ADMIN', 'DOCTOR', 'CLINIC_STAFF', 'LAB_ADMIN', 'LAB_STAFF', 'OPERATOR'];

let clinic: TestClinic;
let lab: TestLab;
let adminOrder: string;     // in the admin doctor's name, at the lab, reported
let doctorOrder: string;    // in the second doctor's name
let reportId: string;
let n = 0;

async function clinicOrder(doctorId: string, phone: string, choice: Record<string, unknown>): Promise<string> {
  n += 1;
  return String((await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: freshName('Patient Crawl'), phone, age_years: 45, sex: 'FEMALE' }, tests: ['CBC', 'HBA1C'],
    urgency: 'ROUTINE', doctor_id: doctorId, lab_choice: choice,
  }, { 'Idempotency-Key': `web-e2e-crawl-${runId()}-${n}` })).id);
}

async function reportOn(orderId: string): Promise<string> {
  for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${orderId}/${step}`);
  n += 1;
  return String((await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${orderId}/reports`, {
    file_id: await uploadReportFile(lab, orderId, testPdf()), tests: ['CBC'],
    values: [{ test_code: 'HB', value_quantity: '13.2', unit: 'g/dL', reference_low: '12.0', reference_high: '15.5',
      flag: 'NORMAL' }] }, { 'Idempotency-Key': `web-e2e-crawl-rep-${runId()}-${n}` })).id);
}

test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
  const atLab = { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id };
  adminOrder = await clinicOrder(clinic.adminDoctorId, freshPhone(), atLab);
  reportId = await reportOn(adminOrder);
  doctorOrder = await clinicOrder(clinic.doctorId, freshPhone(), atLab);
});
test.afterAll(async () => { await teardown(); });

const problems: string[] = [];

/** Waits until the page has finished opening: no "Opening…"/"Loading…" left, the network quiet for a moment. */
async function settle(page: Page): Promise<void> {
  await page.waitForLoadState('networkidle', { timeout: 30_000 }).catch(() => undefined);
  await expect(page.getByText(/^(Opening your page…|Loading…)$/)).toHaveCount(0, { timeout: 30_000 });
  await expect(page.locator('main').first()).toBeVisible();
}

/** axe on the page as shown; serious/critical violations are collected under `label`. */
async function crawl(page: Page, label: string): Promise<void> {
  await settle(page);
  const result = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']).analyze();
  for (const v of result.violations.filter((x) => x.impact === 'serious' || x.impact === 'critical')) {
    problems.push(`${label}: ${v.id} (${v.impact}) at ${v.nodes.map((nd) => nd.target.join(' ')).join(', ').slice(0, 300)}`);
  }
}

function pathFor(path: string, role: Role): string {
  const ids: Record<string, string> = {
    '/orders/:id': role === 'DOCTOR' ? doctorOrder : adminOrder,
    '/lab/orders/:id': adminOrder,
    '/lab/reports/:id': reportId,
    '/operator/members/:id': clinic.id,
    '/operator/orders/:id': adminOrder,
    '/operator/billing/labs/:id': lab.id,
  };
  if (path.includes(':')) {
    const id = ids[path];
    if (!id) throw new Error(`the crawl has no id for ${path}: add one`);
    return path.replace(/:id$/, id);
  }
  return path;
}

async function signedInAs(browser: Browser, role: Role): Promise<{ page: Page; close(): Promise<void> }> {
  const context = await browser.newContext();
  const page = await context.newPage();
  watchNavigations(page);
  const phones: Record<Exclude<Role, 'OPERATOR'>, string> = {
    CLINIC_ADMIN: clinic.adminPhone, DOCTOR: clinic.doctorPhone, CLINIC_STAFF: clinic.staffPhone,
    LAB_ADMIN: lab.adminPhone, LAB_STAFF: lab.staffPhone,
  };
  if (role === 'OPERATOR') await asOperatorPerson(page); else await signIn(page, phones[role]);
  return { page, close: () => context.close() };
}

for (const role of ROLES) {
  test(`every route as ${role}`, async ({ browser }) => {
    test.setTimeout(600_000);
    const { page, close } = await signedInAs(browser, role);
    const allowed = PAGES.filter((p) => p.roles.includes(role));
    expect(allowed.length).toBeGreaterThan(0);
    for (const def of allowed) {
      const path = pathFor(def.path, role);
      await page.goto(path);
      await settle(page);
      // The page itself, not the error page or the refusal.
      await expect(page.getByRole('heading', { name: 'Something went wrong' })).toHaveCount(0);
      await expect(page.getByText('This page is not for your role')).toHaveCount(0);
      await expect(page).toHaveURL(new RegExp(`${path.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`));
      await crawl(page, `${role} ${def.path}`);
    }
    const refused = PAGES.find((p) => !p.roles.includes(role) && !p.path.includes(':'));
    for (const path of ['/account', '/', ...(refused ? [refused.path] : []), '/no-such-page']) {
      await page.goto(path);
      await crawl(page, `${role} ${path}`);
    }
    expectCleanNavigations(page);
    await close();
    expect(problems.filter((p) => p.startsWith(`${role} `))).toEqual([]);
  });
}

test('the patient and public pages in each state', async ({ browser }) => {
  test.setTimeout(600_000);
  const fresh = async () => {
    const context = await browser.newContext();
    const page = await context.newPage();
    watchNavigations(page);
    return { page, close: () => context.close() };
  };

  // Signed out: the public pages, an unknown address, the patient's pages without a link.
  let tab = await fresh();
  for (const path of ['/sign-in', '/join', '/claim-key', '/no-such-page', '/o', '/o/new']) {
    await tab.page.goto(path);
    await crawl(tab.page, `public ${path}`);
  }
  await tab.page.goto(`/o#onp_${'x'.repeat(43)}`);           // a link that does not exist
  await crawl(tab.page, 'patient link not found');
  await tab.close();

  // An order the patient chooses: arrival, code, the order, the lab list, the confirmation, sent.
  const phone = freshPhone();
  let before = await markMessages(phone);
  const chosen = await clinicOrder(clinic.adminDoctorId, phone, { mode: 'ASK_PATIENT' });
  const link = await latestLink(phone, 'ORDER_LINK', before);
  tab = await fresh();
  const { page } = tab;
  await page.goto(link);
  await crawl(page, 'patient arrival (send me the code)');
  before = await markMessages(phone);
  await page.getByRole('button', { name: 'Send me the code' }).click();
  await crawl(page, 'patient code entry');
  await page.getByLabel(/6-digit code/).fill(await latestCode(phone, 'OTP', before));
  await page.getByRole('button', { name: 'Open my order' }).click();
  await expect(page.getByTestId('patient-status')).toHaveText('Waiting for you to choose a lab');
  await rememberPatientSession(page);
  await crawl(page, 'patient order: choose a lab');
  await page.getByLabel(/Your pincode/).fill(lab.pincode);
  await page.getByLabel(/Part of the lab's name/).fill(lab.name.replace(/[-\s]+TEST ONLY$/, ''));
  await page.getByRole('button', { name: 'Show labs' }).click();
  await expect(page.getByRole('button', { name: `Choose ${lab.name}` })).toBeVisible();
  await crawl(page, 'patient lab list');
  await page.getByRole('button', { name: `Choose ${lab.name}` }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await crawl(page, 'patient confirm the lab (dialog)');
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, send it' }).click();
  await expect(page.getByTestId('patient-status')).toHaveText(/Sent to the lab/);
  await crawl(page, 'patient order sent');

  // Results arrive: the results text REPLACES the order's link (one live link per order), so the open order page says
  // a newer link may have been sent (first live run, D1); the results link shows the results.
  before = await markMessages(phone);
  await reportOn(chosen);
  const resultLink = await latestLink(phone, 'RESULT_READY', before);
  await page.reload();
  await expect(page.getByText('A newer link may have been sent to your phone — use the latest text.')).toBeVisible();
  await crawl(page, 'patient order link replaced by the results link');
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('onp')));
  expectCleanNavigations(page);
  await tab.close();

  tab = await fresh();
  await tab.page.goto(resultLink);
  before = await markMessages(phone);
  await tab.page.getByRole('button', { name: 'Send me the code' }).click();
  await tab.page.getByLabel(/6-digit code/).fill(await latestCode(phone, 'OTP', before));
  await tab.page.getByRole('button', { name: 'Open my order' }).click();
  await expect(tab.page.getByRole('heading', { name: 'Your results' })).toBeVisible();
  await rememberPatientSession(tab.page);
  await crawl(tab.page, 'patient results');
  await tab.close();

  // A cancelled order's link.
  const phone2 = freshPhone();
  before = await markMessages(phone2);
  const cancelled = await clinicOrder(clinic.adminDoctorId, phone2, { mode: 'ASK_PATIENT' });
  const cancelledLink = await latestLink(phone2, 'ORDER_LINK', before);
  await apiAs(clinic).must(200, 'POST', `/api/v1/orders/${cancelled}/cancel`, {});
  tab = await fresh();
  await tab.page.goto(cancelledLink);
  await expect(tab.page.getByRole('heading', { name: 'This order was cancelled' })).toBeVisible();
  await crawl(tab.page, 'patient cancelled order');
  await tab.close();

  expect(problems.filter((p) => p.startsWith('public ') || p.startsWith('patient '))).toEqual([]);
});

test('the crawl found no serious or critical violation anywhere', () => {
  expect(problems).toEqual([]);
});
