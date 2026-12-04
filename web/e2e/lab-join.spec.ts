/**
 * A lab joins in the browser (plan WEB C3; catalogue-check.sh steps 2–4): the operator invites a lab → the texted link
 * (opened in the fragment form) → the lab's form: address, its LOCATION FROM THE PINCODE (B5 — never typed), the
 * registration, opening hours, its admin → the stored location equals the pincode's point (read back as the operator)
 * → approved → the admin prices two tests and switches accepting on in the browser → a clinic's lab list for that
 * pincode shows the lab at the expected distance (0 km: the same pincode centre), with the two prices. (The approximate
 * pincode's refusal is unit-tested only: the seed's approximate pincodes are not named to the run.)
 */
import { expect, test } from '@playwright/test';
import { latestLink, markMessages } from './support/captured';
import { expectAxeClean, expectCleanNavigations, watchNavigations } from './support/leaks';
import { apiAs, approve, call, freshName, freshPhone, makeClinic, operator, PINCODE, runId, sessionCaller, signIn,
  teardown, type TestClinic } from './support/world';

let clinic: TestClinic;
test.beforeAll(async () => { clinic = await makeClinic(); });
test.afterAll(async () => { await teardown(); });

test('a lab joins in the browser with its location from the pincode and appears in the lab list', async ({ page }) => {
  test.setTimeout(240_000);
  watchNavigations(page);
  const adminPhone = freshPhone();
  const legalName = `Web E2E Join Lab ${runId()} - TEST ONLY`;
  const before = await markMessages(adminPhone);
  const invite = await operator.must(201, 'POST', '/api/v1/admin/invites',
    { kind: 'LAB', legal_name: legalName, channel: 'SMS', destination: adminPhone });
  const labId = String(invite.member_id);
  const link = await latestLink(adminPhone, 'MEMBER_INVITE', before);
  const point = (await call('GET', `/api/v1/public/pincodes/${PINCODE}`, 'none')).body;
  expect(point.pincode).toBe(PINCODE);

  expect(link).toMatch(/^\/join#oni_/);   // texted in the fragment form since web review r2 (API2-12)
  await page.goto(link);
  await expect(page).toHaveURL(/\/join$/);
  await page.getByLabel(/Address line 1/).fill('7 Join Lab Road');
  await page.getByLabel(/^City/).fill('Bengaluru');
  await page.getByLabel(/^State \*/).selectOption('KA');
  await page.getByLabel(/^Pincode \*/).fill(PINCODE);
  await expect(page.getByLabel(/Pincode for the lab's location/)).toHaveValue(PINCODE);
  await page.getByRole('button', { name: 'Find this pincode\'s location' }).click();
  await expect(page.getByTestId('lab-location')).toContainText(`centre of pincode ${PINCODE}`);
  await expect(page.getByLabel(/latitude|longitude/i)).toHaveCount(0);
  await page.getByLabel(/^Registration number/).fill(`KA/CE/JOIN/${runId()}`);
  await page.getByLabel(/State that registered the lab/).selectOption('KA');
  await page.getByLabel('Opens (row 1)').fill('07:00');
  await page.getByLabel('Closes (row 1)').fill('20:00');
  await page.getByLabel(/Your full name/).fill(freshName('Lab Joiner'));
  await page.getByLabel(/Your mobile number/).fill(adminPhone.slice(3));
  await expectAxeClean(page);
  await page.getByRole('button', { name: 'Send to the network' }).click();
  await expect(page.getByRole('heading', { name: 'You have joined' })).toBeVisible();

  // The stored location is the pincode's own point (nothing typed, nothing rounded by the page).
  const view = await operator.must(200, 'GET', `/api/v1/admin/members/${labId}`);
  expect(view.profile.location).toEqual({ latitude: point.latitude, longitude: point.longitude });
  expect(view.profile.opening_hours).toEqual([{ day: 'MON', opens: '07:00', closes: '20:00' }]);

  await signIn(page, adminPhone);
  const token = await page.evaluate(() => String((JSON.parse(sessionStorage.getItem('ons.session') ?? '{}') as
    { token?: unknown }).token ?? ''));
  await approve(labId, token, 'CE_REGISTRATION');

  // Two prices and the accepting switch, in the browser.
  await page.goto('/lab/tests');
  // A new lab offers nothing yet: each test is added through "Offer a test" (the per-row "New price" boxes exist only for
  // tests already offered — the first live run, plan WEB D1, found the journey looking for them).
  const offer = page.getByRole('form', { name: 'Offer a test' });
  for (const [code, rupees] of [['CBC', '310'], ['HBA1C', '520']] as const) {
    await offer.getByLabel(/^Test/).selectOption(code);
    await offer.getByLabel(/^Price in rupees/).fill(rupees);
    await offer.getByRole('button', { name: 'Save the price' }).click();
    await expect(offer.getByRole('status')).toContainText(`at ₹${rupees}`);
  }
  await expect.poll(async () => {
    const list = await sessionCaller(token).must(200, 'GET', '/api/v1/members/me/tests');
    return (list.items as Array<{ code: string; price_paise: number }>).filter((i) => ['CBC', 'HBA1C'].includes(i.code))
      .map((i) => `${i.code}:${i.price_paise}`).sort();
  }).toEqual(['CBC:31000', 'HBA1C:52000']);
  await page.goto('/lab/profile');
  // The box shows the SERVER's state: it ticks once the change is saved (Playwright's check() wants it at once — D1).
  const accepting = page.getByRole('checkbox', { name: 'Accept new orders' });
  await accepting.click();
  await expect(accepting).toBeChecked();
  await expect.poll(async () => (await sessionCaller(token).must(200, 'GET', '/api/v1/members/me')).accepting_orders)
    .toBe(true);

  // A clinic's list for the same pincode shows the lab at the pincode's centre: 0 km.
  const list = await apiAs(clinic).must(200, 'GET',
    `/api/v1/lab-list?tests=CBC,HBA1C&pincode=${PINCODE}&name=${encodeURIComponent('Join Lab')}&limit=20`);
  const row = (list.items as Array<{ lab_id: string; distance_km: number; total_price_paise: number }>)
    .find((r) => r.lab_id === labId);
  expect(row).toBeDefined();
  expect(row!.distance_km).toBeLessThanOrEqual(0.1);
  expect(row!.total_price_paise).toBe(83000);
  expectCleanNavigations(page);
});
