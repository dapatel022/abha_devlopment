/**
 * The ABDM journey in the browser (plan WEB D1 Step 1; abdm-check.sh steps 3, 5–8, 16, 21, 22) — ONLY against the FAKE
 * ABDM gateway that `scripts/verify/web-e2e.sh --abdm` starts (tests/fake_abdm on 127.0.0.1; its address arrives in
 * E2E_FAKE_ABDM). No call goes to any real ABDM host.
 *
 *  1. The run's operator PERSON makes the lab ready on the ABDM page: the switch says On; the lab's row says what is
 *     missing; its HIP name and data-processing agreement saved in the browser; the bridge check; the row says Ready.
 *  2. An order sent WITH an ABHA number: the patient opens the RESULT link, says "Yes" → the page shows the API's own
 *     WAITING_FOR_ABHA_CHECK message; the patient confirms the ABHA ON THE ORDER with ABDM's code (the step this journey
 *     found missing — D1 fix, DONT-DO #130) → linked by the worker → after a reload the page shows ADDED, word for word
 *     what the API says to that patient.
 *  3. An order sent WITHOUT an ABHA: the patient names their own KYC-backed ABHA number, says "Yes" in the same step →
 *     bound and linked → ADDED.
 *  4. The lab withdraws order 2's report as WRONG_PATIENT → the operator's "linked, then withdrawn" table lists it
 *     FIRST; the operator marks order 3's ABHA as another person's in the browser → its care context WRONG_PATIENT.
 * After every journey: no run secret in the browser, no token in an address.
 */
import { expect, test, type Page } from '@playwright/test';
import { latestLink, markMessages } from './support/captured';
import { expectAxeClean, expectCleanNavigations, expectNoPatientDataInBrowser, watchNavigations } from './support/leaks';
import { remember, remembered } from './support/secrets';
import { apiAs, asOperatorPerson, call, freshAbhaNumber, freshHfrId, freshName, freshPhone, makeClinic, makeLab,
  openPatientLink, operator, ownerSql, patientTokenOf, runId, teardown, testPdf, uploadReportFile, waitUntil,
  type Json, type TestClinic, type TestLab } from './support/world';

const FAKE = process.env.E2E_FAKE_ABDM ?? '';
test.describe.configure({ mode: 'serial' });

let clinic: TestClinic;
let lab: TestLab;
let hfr: string;
const orders: { withAbha?: { id: string; reportId: string }; withoutAbha?: string } = {};

test.beforeAll(async () => {
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(FAKE)) {
    throw new Error('E2E_FAKE_ABDM is not the local fake gateway: run through scripts/verify/web-e2e.sh --abdm');
  }
  const status = await operator.must(200, 'GET', '/api/v1/admin/abdm/status');
  expect(status.enabled).toBe(true);
  for (const host of Object.values(status.hosts as Record<string, string>)) expect(host).toBe('OK');
  clinic = await makeClinic();
  hfr = freshHfrId();
  lab = await makeLab({ hfrId: hfr });
});
test.afterAll(async () => { await teardown(); });

// ------------------------------------------------------------------------------------------------ the fake gateway
async function fake(control: string, body: Json): Promise<Json> {
  const res = await fetch(`${FAKE}/_control/${control}`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body) });
  expect(res.status).toBe(200);
  return await res.json() as Json;
}
async function fakeState(): Promise<Json> {
  return await (await fetch(`${FAKE}/_control/state`)).json() as Json;
}
/** The TEST ABHA the fake's next M1 login verifies — the order's patient (S-1: name, gender and year must agree). */
async function fakeProfile(abhaNumber: string, fullName: string): Promise<void> {
  const words = fullName.split(/\s+/);
  const address = `${words[0]!.toLowerCase()}.${runId().toLowerCase()}${Math.floor(Math.random() * 1e4)}@sbx`;
  remember(address);
  await fake('profile', { ABHANumber: abhaNumber, preferredAbhaAddress: address, firstName: words[0],
    middleName: words.slice(1, -1).join(' '), lastName: words[words.length - 1], gender: 'F', yearOfBirth: '1984',
    kycVerified: true, mobile: '' });
}

// ------------------------------------------------------------------------------------------------------- orders
let n = 0;
/** A clinic's HbA1c order at the lab, accepted, sampled and reported (as abdm-check.sh's order + report). */
async function reportedOrder(phone: string, name: string, abhaNumber: string | null): Promise<{ id: string; reportId: string; link: string }> {
  n += 1;
  const order = await apiAs(clinic).must(201, 'POST', '/api/v1/orders', {
    patient: { full_name: name, phone, birth_date: '1984-05-01', sex: 'FEMALE', ...(abhaNumber ? { abha_number: abhaNumber } : {}) },
    tests: ['HBA1C'], urgency: 'ROUTINE', doctor_id: clinic.adminDoctorId,
    lab_choice: { mode: 'PATIENT_CHOSE_IN_CLINIC', lab_id: lab.id },
  }, { 'Idempotency-Key': `web-e2e-abdm-${runId()}-${n}` });
  const id = String(order.id);
  for (const step of ['accept', 'sample-collected']) await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${id}/${step}`);
  const before = await markMessages(phone);
  const interpreter = freshName('Dr. Path');
  const report = await apiAs(lab).must(201, 'POST', `/api/v1/lab/orders/${id}/reports`, {
    file_id: await uploadReportFile(lab, id, testPdf()), tests: ['HBA1C'],
    values: [{ test_code: 'HBA1C', value_quantity: '6.4271', unit: '%', reference_high: '5.7', flag: 'HIGH' }],
    interpreter: { name: interpreter, registration_number: 'KA/PATH/77' },
    conclusion: 'Raised HbA1c; repeat in three months.',
  }, { 'Idempotency-Key': `web-e2e-abdm-rep-${runId()}-${n}` });
  return { id, reportId: String(report.id), link: await latestLink(phone, 'RESULT_READY', before) };
}

/** What the API says to THIS patient now (the page must show the same words). */
async function apiAbha(page: Page): Promise<Json> {
  const answer = await call('GET', '/api/v1/patient/order/abha', 'none', undefined,
    { 'X-Patient-Token': await patientTokenOf(page) });
  expect(answer.status).toBe(200);
  return answer.body;
}

async function linkedState(orderId: string): Promise<string> {
  return ownerSql(`SELECT coalesce(string_agg(state::text, ','), '') FROM abdm_care_contexts WHERE order_id = '${orderId}'`);
}

// ------------------------------------------------------------------------------------------------------ journeys
test('1. the operator makes the lab ready for ABHA on the ABDM page', async ({ page }) => {
  watchNavigations(page);
  await asOperatorPerson(page);
  await page.goto('/operator/abdm');
  await expect(page.getByTestId('abdm-switch')).toHaveText('On');
  const row = page.getByTestId(`lab-${lab.id}`);
  await expect(row).toContainText('Not ready');
  await expect(row).toContainText('no patient-facing name');
  await expect(row).toContainText('no data-processing agreement');
  await expectAxeClean(page);

  await row.getByRole('button', { name: 'Set this lab\'s ABDM details' }).click();
  const form = page.getByRole('form', { name: `Set this lab's ABDM details ${lab.id}` });
  await form.getByLabel(/Patient-facing name/).fill(`Web Lab ${runId()}`.slice(0, 15));
  await form.getByLabel(/Data-processing agreement signed on/).fill('2026-11-20');
  await form.getByLabel(/Agreement reference/).fill(`DPA-WEB-${runId()}`);
  await form.getByRole('button', { name: 'Save' }).click();
  // Web review r2 (SEC2-4): asked first, naming the lab and the effect.
  await page.getByRole('dialog', { name: 'Save this lab\'s ABDM details?' }).getByRole('button', { name: 'Yes, save' }).click();
  await expect(form.getByText('Saved.')).toBeVisible();

  // The fake's bridge lists this lab as a HIP; the operator's check reads it.
  await fake('bridge-services', { services: [{ id: hfr, name: 'Web E2E lab', isHip: true, isHiu: false, active: true }] });
  await page.getByRole('button', { name: 'Check which labs are linked to the bridge' }).click();
  await expect(page.getByText(/labs are linked as HIPs/)).toBeVisible();
  await page.reload();
  await expect(page.getByTestId(`lab-${lab.id}`)).toContainText('Ready');
  const labs = await operator.must(200, 'GET', '/api/v1/admin/abdm/labs');
  const mine = (labs.items as Json[]).find((l) => l.member_id === lab.id)!;
  expect([mine.ready, mine.missing]).toEqual([true, []]);
  expect(await ownerSql(`SELECT count(*) FROM audit_events WHERE action = 'abdm.lab_profile_updated' AND subject_id = '${lab.id}'`))
    .toBe('1');
  expectCleanNavigations(page);
});

test('2. an order with an ABHA: "Yes", the ABHA on the order confirmed by code, then ADDED — the API\'s own words', async ({ page }) => {
  watchNavigations(page);
  const phone = freshPhone();
  const name = freshName('Patient Abdm');
  const abha = freshAbhaNumber();
  const order = await reportedOrder(phone, name, abha);
  orders.withAbha = { id: order.id, reportId: order.reportId };
  await openPatientLink(page, order.link, phone);
  await expect(page.getByRole('heading', { name: 'Your results' })).toBeVisible();
  await expect(page.getByText(`ABHA on this order: XXXX-XXXX-XX-${abha.slice(-4)}`)).toBeVisible();

  const question = page.getByTestId('abha-question');
  await question.getByRole('radio', { name: /Yes, add these results/ }).check();
  await question.getByRole('button', { name: 'Save my answer' }).click();
  let said = await waitUntil('the answer is recorded', 30, async () => {
    const now = await apiAbha(page);
    return now.publish_status === 'WAITING_FOR_ABHA_CHECK' ? now : null;
  });
  await expect(page.getByTestId('abha-message')).toHaveText(String(said.message));

  // The step the message asks for: ABDM's code to the ABHA's own mobile (the fake's test code).
  await fakeProfile(abha, name);
  const check = page.getByRole('region', { name: 'Confirm the ABHA on this order' });
  await check.getByRole('button', { name: 'Ask ABDM for the code' }).click();
  await expect(check.getByText(/ABDM sent a code to/)).toBeVisible();
  const login = (await fakeState()).requests.filter((r: Json) => r.op === 'ABHA_LOGIN_OTP').pop() as Json;
  expect(login.decrypted.loginId).toBe(abha);     // the fake decrypted the ORDER's number (nothing typed)
  await check.getByLabel(/Code from ABDM/).fill('123456');
  await check.getByRole('button', { name: 'Confirm my ABHA' }).click();
  await expect(page.getByText('Your ABHA is confirmed for this order.')).toBeVisible();
  expect(await ownerSql(`SELECT method || '|' || kyc_verified FROM abha_verifications WHERE order_id = '${order.id}'`))
    .toBe('M1_ABHA_NUMBER_OTP|true');

  // The worker links it (token, then the care context); the page says what the API says after a reload.
  await waitUntil('the care context is LINKED', 60, async () => (await linkedState(order.id)) === 'LINKED');
  await page.reload();
  said = await apiAbha(page);
  expect(said.publish_status).toBe('ADDED');
  await expect(page.getByTestId('abha-message')).toHaveText(String(said.message));
  await expectAxeClean(page);
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('onp')));
  expectCleanNavigations(page);
});

test('3. an order without an ABHA: the patient names their own ABHA, says "Yes" in the same step → ADDED', async ({ page }) => {
  watchNavigations(page);
  const phone = freshPhone();
  const name = freshName('Patient Ownabha');
  const order = await reportedOrder(phone, name, null);
  orders.withoutAbha = order.id;
  await openPatientLink(page, order.link, phone);
  let said = await apiAbha(page);
  expect(said.reason).toBe('NO_ABHA_NUMBER');
  await expect(page.getByTestId('abha-message')).toHaveText(String(said.message));

  const own = freshAbhaNumber();
  await fakeProfile(own, name);
  const confirm = page.getByRole('region', { name: 'Confirm your own ABHA' });
  await confirm.getByRole('textbox', { name: /^ABHA number/ }).fill(own);
  await confirm.getByRole('button', { name: 'Ask ABDM for the code' }).click();
  await confirm.getByLabel(/Code from ABDM/).fill('123456');
  await confirm.getByRole('radio', { name: /Yes, add these results/ }).check();
  await confirm.getByRole('button', { name: 'Confirm my ABHA' }).click();
  await expect(page.getByText('Your ABHA is confirmed for this order.')).toBeVisible();
  expect(await ownerSql(`SELECT decision || '|' || channel FROM abha_agreements WHERE order_id = '${order.id}' ORDER BY seq DESC LIMIT 1`))
    .toBe('AGREED|ABHA_HOLDER_OTP');   // the holder's answer, sent with ABDM's code (P6-15)

  await waitUntil('the care context is LINKED', 60, async () => (await linkedState(order.id)) === 'LINKED');
  await page.reload();
  said = await apiAbha(page);
  expect(said.publish_status).toBe('ADDED');
  expect(said.abha_verified).toBe(true);
  await expect(page.getByTestId('abha-message')).toHaveText(String(said.message));
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('onp')));
  expectCleanNavigations(page);
});

test('4. the operator: linked-then-withdrawn lists a wrong-patient withdrawal first; the wrong-ABHA mark', async ({ page }) => {
  test.skip(!orders.withAbha || !orders.withoutAbha, 'needs journeys 2 and 3');
  watchNavigations(page);
  const withAbha = orders.withAbha!.id;
  const withoutAbha = orders.withoutAbha!;
  await apiAs(lab).must(200, 'POST', `/api/v1/lab/orders/${withAbha}/reports/${orders.withAbha!.reportId}/withdraw`,
    { reason: 'WRONG_PATIENT' });

  await asOperatorPerson(page);
  await page.goto('/operator/abdm');
  const first = page.getByTestId('linked-withdrawn').locator('tbody tr').first();
  await expect(first).toContainText(withAbha);
  await expect(first).toContainText('Entered for the wrong patient');

  // The wrong-ABHA mark on order 3 (linked): a reason code only, after a confirmation.
  await page.getByLabel(/^Order id/).fill(withoutAbha);
  await page.getByLabel(/^Reason/).selectOption('PATIENT_REPORTED');
  await page.getByRole('button', { name: 'Mark the ABHA as wrong' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText(withoutAbha);
  // Web review r3 (UX3-10): the order was read first — its reference is in the dialog.
  const ref = withoutAbha.replace(/-/g, '').slice(0, 8).toUpperCase();
  await expect(dialog).toContainText(`Order ${ref.slice(0, 4)}-${ref.slice(4)}`);
  await dialog.getByRole('button', { name: 'Mark the ABHA as wrong' }).click();
  await expect(page.getByText(/Done: 1 links marked/)).toBeVisible();
  expect(await linkedState(withoutAbha)).toBe('WRONG_PATIENT');
  expect(await ownerSql(`SELECT count(*) FROM audit_events WHERE subject_id = '${withoutAbha}' AND action = 'abdm.wrong_abha_marked'`))
    .toBe('1');
  await expectAxeClean(page);
  expectCleanNavigations(page);
});
