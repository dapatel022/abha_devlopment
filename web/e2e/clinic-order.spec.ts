/**
 * Placing orders in the browser (plan WEB A11; orders-check.sh modes ①, ②a, ③): a doctor records the lab the patient
 * chose (URGENT), staff record the doctor's suggestion the patient agreed to, and a doctor asks the patient to choose.
 * Each order is read back through the API as the clinic: choice mode, who chose, the price snapshot, the urgency.
 * The lab is found by part of its unique name in the server-ordered list (earlier runs leave many labs at 560034).
 */
import { expect, test, type Page } from '@playwright/test';
import { expectAxeClean, expectCleanNavigations, expectNoPatientDataInBrowser, watchNavigations } from './support/leaks';
import { remembered } from './support/secrets';
import { LAB_PRICES, apiAs, freshName, freshPhone, makeClinic, makeLab, signIn, teardown, type TestClinic,
  type TestLab } from './support/world';

test.describe.configure({ mode: 'serial' });

let clinic: TestClinic;
let lab: TestLab;
test.beforeAll(async () => {
  clinic = await makeClinic();
  lab = await makeLab();
});
test.afterAll(async () => { await teardown(); });

async function fillPatientAndTests(page: Page, name: string, phone: string) {
  await page.getByLabel(/Patient's full name/).fill(name);
  await page.getByLabel(/Patient's mobile number/).fill(phone.slice(3));
  await page.getByLabel(/Type the mobile number again/).fill(phone.slice(3));
  await page.getByRole('radio', { name: 'Female' }).check();
  await page.getByLabel(/Age in years/).fill('38');
  await page.getByRole('checkbox', { name: /\sCBC$/ }).check();
  await page.getByRole('checkbox', { name: /\sHBA1C$/ }).check();
}

async function pickOurLab(page: Page) {
  await page.getByLabel(/Patient's pincode/).fill(lab.pincode);
  await page.getByLabel(/Part of the lab's name/).fill(lab.name.replace(' - TEST ONLY', ''));
  await page.getByRole('button', { name: 'Show labs' }).click();
  const row = page.getByRole('radio', { name: new RegExp(lab.name.replace(/[-\s]+TEST ONLY$/, '')) });
  await expect(row).toBeVisible();
  await expect(page.getByText(/The name was searched only within/)).toBeVisible();
  await row.check();
}

/** "Review order" shows the summary (the mobile read back in groups); only "Place order" there sends (Y-1). */
async function placeAndOpen(page: Page, phone?: string): Promise<string> {
  await page.getByRole('button', { name: 'Review order' }).click();
  const review = page.getByRole('dialog', { name: 'Check the order before placing it' });
  if (phone) await expect(review).toContainText(`+91 ${phone.slice(3, 8)} ${phone.slice(8)}`);
  await review.getByRole('button', { name: 'Place order' }).click();
  await page.waitForURL(/\/orders\/[0-9a-f-]{36}$/);
  await expect(page.getByText(/^Order [0-9A-Z]{4}-[0-9A-Z]{4} was placed/)).toBeVisible();
  return page.url().split('/').pop()!;
}

const EXPECTED_TOTAL = LAB_PRICES.CBC! + LAB_PRICES.HBA1C!;

test('① a doctor records the lab the patient chose, marked urgent', async ({ page }) => {
  watchNavigations(page);
  await signIn(page, clinic.doctorPhone);
  await page.getByRole('link', { name: 'New order' }).first().click();
  await expect(page).toHaveURL(/\/orders\/new$/);
  await expect(page.getByLabel(/Doctor the order is in the name of/)).toHaveCount(0);
  const patientName = freshName('Patient One');
  const patientPhone = freshPhone();
  await fillPatientAndTests(page, patientName, patientPhone);
  await page.getByRole('radio', { name: /Urgent/ }).check();
  await page.getByRole('radio', { name: /The patient chose a lab here/ }).check();
  await pickOurLab(page);
  await expectAxeClean(page);
  const id = await placeAndOpen(page, patientPhone);

  const order = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${id}`);
  expect(order.status).toBe('SENT');
  expect(order.choice_mode).toBe('PATIENT_CHOSE_IN_CLINIC');
  expect(order.chosen_by).toBe('PATIENT');
  expect(order.urgency).toBe('URGENT');
  expect(order.doctor.id).toBe(clinic.doctorId);
  expect(order.lab.id).toBe(lab.id);
  expect(order.sends).toHaveLength(1);
  expect(order.sends[0].total_price_paise).toBe(EXPECTED_TOTAL);
  expect(Object.fromEntries(order.sends[0].prices.map((p: { code: string; price_paise: number }) => [p.code, p.price_paise])))
    .toEqual({ CBC: LAB_PRICES.CBC, HBA1C: LAB_PRICES.HBA1C });
  expect(order.tests.map((t: { code: string }) => t.code)).toEqual(['CBC', 'HBA1C']);
  // What the person TYPED is what was stored (fill → save → read back; web review r1, API-14).
  expect(order.patient.full_name).toBe(patientName);
  expect(order.patient.sex).toBe('FEMALE');
  expect(order.patient.age_years).toBe(38);
  expect(String(order.patient.phone_mask).slice(-2)).toBe(patientPhone.slice(-2));
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('ons_')));
  expectCleanNavigations(page);
});

test('②a staff record the doctor\'s suggestion the patient agreed to', async ({ page }) => {
  await signIn(page, clinic.staffPhone);
  await page.goto('/orders/new');
  await page.getByLabel(/Doctor the order is in the name of/).selectOption({ label: clinic.doctorName });
  await fillPatientAndTests(page, freshName('Patient Two'), freshPhone());
  await page.getByRole('radio', { name: /The doctor suggests a lab/ }).check();
  await pickOurLab(page);
  await page.getByLabel(/The patient agreed to this lab/).check();
  const id = await placeAndOpen(page);

  const order = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${id}`);
  expect(order.status).toBe('SENT');
  expect(order.choice_mode).toBe('DOCTOR_PRESELECTED');
  expect(order.chosen_by).toBe('DOCTOR_WITH_PATIENT_AGREEMENT');
  expect(order.urgency).toBe('ROUTINE');
  expect(order.doctor.id).toBe(clinic.doctorId);
  expect(order.sends[0].total_price_paise).toBe(EXPECTED_TOTAL);
  expect(order.sends[0].evidence_actor_type).toBe('DASHBOARD_USER');
});

test('③ a doctor asks the patient to choose', async ({ page }) => {
  await signIn(page, clinic.doctorPhone);
  await page.goto('/orders/new');
  await fillPatientAndTests(page, freshName('Patient Three'), freshPhone());
  await page.getByRole('radio', { name: /Ask the patient to choose/ }).check();
  await expect(page.getByLabel(/Patient's pincode/)).toHaveCount(0);
  const id = await placeAndOpen(page);

  const order = await apiAs(clinic).must(200, 'GET', `/api/v1/orders/${id}`);
  expect(order.status).toBe('AWAITING_PATIENT_CHOICE');
  expect(order.choice_mode).toBe('ASK_PATIENT');
  expect(order.chosen_by).toBeNull();
  expect(order.lab).toBeNull();
  expect(order.sends).toHaveLength(0);
});
