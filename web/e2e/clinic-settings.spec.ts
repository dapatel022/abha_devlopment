/**
 * Admin settings and the doctor's shortlist in the browser (plan WEB A9, A14), read back through the API:
 * a clinic admin turns doctor visibility on, adds a doctor, authorises software from the directory and withdraws it,
 * creates an API key (shown once; it works) and revokes it (refused on its next request); a DOCTOR reaches the
 * shortlist page, adds the run's lab and removes it.
 */
import { expect, test } from '@playwright/test';
import { expectAxeClean, expectCleanNavigations, watchNavigations } from './support/leaks';
import { remember } from './support/secrets';
import { apiAs, call, freshName, makeClinic, makeEhrApp, makeLab, runId, sessionCaller, signIn, teardown,
  type TestClinic, type TestLab } from './support/world';

test.describe.configure({ mode: 'serial' });

let clinic: TestClinic;
let lab: TestLab;
let app: { id: string; name: string };
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
  app = await makeEhrApp(clinic, { authorise: false });
});
test.afterAll(async () => { await teardown(); });

test('a clinic admin changes visibility, adds a doctor and authorises then withdraws software', async ({ page }) => {
  watchNavigations(page);
  await signIn(page, clinic.adminPhone);
  await page.getByRole('navigation', { name: 'Main menu' }).getByRole('link', { name: 'Settings' }).click();
  await expect(page).toHaveURL(/\/clinic\/settings$/);
  await expect(page.getByText(/Seeing is not acting/)).toBeVisible();
  await expectAxeClean(page);

  // A click, not check(): the box changes only after the confirmation (web review r1, Y-4).
  await page.getByLabel(/Every doctor of the clinic can see all its orders/).click();
  // Asked first, naming the effect (web review r1, Y-4 / UX-34); then said saved.
  await expect(page.getByRole('dialog')).toContainText('Every doctor of the clinic will see all its orders');
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, change it' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Saved: every doctor of the clinic sees all its orders' })).toBeVisible();
  await expect.poll(async () => (await apiAs(clinic).must(200, 'GET', '/api/v1/members/me')).doctors_see_all_clinic_orders)
    .toBe(true);

  const name = freshName('Dr. Added');
  await page.getByLabel(/New doctor's full name/).fill(name);
  await page.getByLabel(/New doctor's medical council/).selectOption('SMC-KA');
  await page.getByLabel(/New doctor's registration number/).fill(`KA/ADD/${runId()}`);
  await page.getByRole('button', { name: 'Add the doctor' }).click();
  await expect(page.getByText(name, { exact: true })).toBeVisible();
  const doctors = await apiAs(clinic).must(200, 'GET', '/api/v1/members/me/doctors');
  const added = doctors.items.find((d: { full_name: string }) => d.full_name === name);
  expect(added.council).toBe('SMC-KA');
  expect(added.verification_status).toBe('PENDING');

  await page.getByLabel(/Software to authorise/).selectOption({ label: app.name });
  await page.getByRole('button', { name: 'Authorise' }).click();
  await expect(page.getByRole('button', { name: `Withdraw the authorisation of ${app.name}` })).toBeVisible();
  let grants = (await apiAs(clinic).must(200, 'GET', '/api/v1/members/me/app-authorisations')).items;
  const grant = grants.find((g: { app_member_id: string }) => g.app_member_id === app.id);
  expect(grant.revoked_at).toBeNull();
  await page.getByRole('button', { name: `Withdraw the authorisation of ${app.name}` }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Withdraw' }).click();
  await expect(page.getByRole('button', { name: `Withdraw the authorisation of ${app.name}` })).toHaveCount(0);
  grants = (await apiAs(clinic).must(200, 'GET', '/api/v1/members/me/app-authorisations')).items;
  // The clinic's list shows live authorisations only: the withdrawn one is gone (or, if listed, revoked).
  const after = grants.find((g: { id: string }) => g.id === grant.id);
  expect(after === undefined || after.revoked_at !== null).toBe(true);
  expectCleanNavigations(page);
});

test('a clinic admin creates an API key (shown once, it works) and revokes it', async ({ page }) => {
  await signIn(page, clinic.adminPhone);
  await page.goto('/settings/api-keys');
  await page.getByLabel(/Name of the new key/).fill('web e2e check');
  await page.getByRole('button', { name: 'Create the key' }).click();
  const shown = page.locator('code.secret');
  await expect(shown).toBeVisible();
  const key = (await shown.textContent()) ?? '';
  remember(key);
  expect((await call('GET', '/api/v1/members/me', { key })).status).toBe(200);
  await page.getByRole('button', { name: 'I have stored it' }).click();
  await expect(page.locator('code.secret')).toHaveCount(0);
  expect(await page.content()).not.toContain(key);
  await page.getByRole('button', { name: 'Revoke web e2e check' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Revoke the key' }).click();
  await expect(page.getByRole('button', { name: 'Revoke web e2e check' })).toHaveCount(0);
  expect((await call('GET', '/api/v1/members/me', { key })).status).toBe(401);
});

test('a doctor adds the run\'s lab to the shortlist and removes it', async ({ page }) => {
  await signIn(page, clinic.doctorPhone);
  await page.getByRole('navigation', { name: 'Main menu' }).getByRole('link', { name: 'Shortlist' }).click();
  await expect(page).toHaveURL(/\/clinic\/shortlist$/);
  await page.getByLabel(/Find labs that do/).selectOption('CBC');
  await page.getByLabel(/Patient's pincode/).fill(lab.pincode);
  await page.getByLabel(/Part of the lab's name/).fill(lab.name.replace(' - TEST ONLY', ''));
  await page.getByRole('button', { name: 'Show labs' }).click();
  await page.getByRole('radio', { name: new RegExp(lab.name.replace(' - TEST ONLY', '')) }).check();
  await page.getByRole('button', { name: `Add ${lab.name} to your shortlist` }).click();
  await expect(page.getByRole('button', { name: `Remove ${lab.name} from your shortlist` })).toBeVisible();
  const token = await page.evaluate(() => JSON.parse(sessionStorage.getItem('ons.session') ?? '{}').token as string);
  const doctor = sessionCaller(token);
  let items = (await doctor.must(200, 'GET', '/api/v1/lab-shortlist')).items;
  expect(items.map((i: { lab_id: string }) => i.lab_id)).toContain(lab.id);
  await page.getByRole('button', { name: `Remove ${lab.name} from your shortlist` }).click();
  await expect(page.getByRole('button', { name: `Remove ${lab.name} from your shortlist` })).toHaveCount(0);
  items = (await doctor.must(200, 'GET', '/api/v1/lab-shortlist')).items;
  expect(items.map((i: { lab_id: string }) => i.lab_id)).not.toContain(lab.id);
});
