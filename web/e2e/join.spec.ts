/**
 * Joining in the browser (plan WEB A8; members-join-check.sh steps 1–10): the operator invites a clinic → the link is
 * read from the capture inbox → the clinic's form is filled in the browser (the token leaves the address bar) → its
 * admin signs in → the operator approves → Orders opens; then a staff invite is accepted in another browser and the
 * staff member signs in. Stored values are read back as the owner.
 * Plan WEB B10 (SEC-2): the clinic's link is opened in the FRAGMENT form (`/join#oni_…` — the shape the texts move to;
 * the backend still texts `/join/oni_…`) and no request's path or query carries its token; the staff link is opened in
 * the old path form exactly as texted, and only that one document request carries it — no API call does.
 */
import { expect, test } from '@playwright/test';
import { markMessages, latestLink } from './support/captured';
import { expectAxeClean, expectCleanNavigations, expectNoPatientDataInBrowser, expectTokenNeverInRequestUrls, watchNavigations,
  watchRequests } from './support/leaks';
import { remembered } from './support/secrets';
import { freshName, freshPhone, operator, ownerSql, runId, sessionCaller, signIn, teardown } from './support/world';

test.describe.configure({ mode: 'serial' });
test.afterAll(async () => { await teardown(); });

test('a clinic joins by its invite link, signs in, is approved and opens Orders; staff join too', async ({ browser }) => {
  const adminPhone = freshPhone();
  const legalName = `Web E2E Join Clinic ${runId()} - TEST ONLY`;
  const doctorName = freshName('Dr. Join');
  let before = await markMessages(adminPhone);
  const invite = await operator.must(201, 'POST', '/api/v1/admin/invites',
    { kind: 'CLINIC', legal_name: legalName, channel: 'SMS', destination: adminPhone });
  const memberId = String(invite.member_id);
  const link = await latestLink(adminPhone, 'MEMBER_INVITE', before);
  expect(link).toMatch(/^\/join\/oni_/);

  const inviteToken = link.slice('/join/'.length);
  const admin = await browser.newContext();
  const page = await admin.newPage();
  watchNavigations(page);
  watchRequests(page);
  await page.goto(`/join#${inviteToken}`);
  await expect(page).toHaveURL(/\/join$/);
  await expect(page.getByText(legalName)).toBeVisible();
  await expect(page.getByLabel(/Address line 1/)).toBeVisible();
  await expectAxeClean(page);

  await page.getByLabel(/Address line 1/).fill('9 Test Lane');
  await page.getByLabel(/^City/).fill('Bengaluru');
  await page.getByLabel(/^State/).selectOption('KA');
  await page.getByLabel(/^Pincode/).fill('560034');
  await page.getByLabel(/Doctor 1: full name/).fill(doctorName);
  await page.getByLabel(/Doctor 1: medical council/).selectOption('SMC-KA');
  await page.getByLabel(/Doctor 1: registration number/).fill(`KA/JOIN/${runId()}`);
  await page.getByLabel(/Your full name/).fill(doctorName);
  await page.getByLabel(/Your mobile number/).fill(adminPhone.slice(3));
  await page.getByLabel(/Are you one of these doctors/).selectOption('0');
  await page.getByRole('button', { name: 'Send to the network' }).click();
  await expect(page.getByRole('heading', { name: 'You have joined' })).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem('oni.invite'))).toBeNull();
  expectTokenNeverInRequestUrls(page, inviteToken);

  const stored = await ownerSql(`SELECT verification_status || '|' || (channel_confirmed_at IS NOT NULL) || '|' || `
    + `legal_name || '|' || address_line1 || '|' || pincode FROM members WHERE id = '${memberId}'`);
  expect(stored).toBe(`PENDING|true|${legalName}|9 Test Lane|560034`);

  await page.getByRole('link', { name: 'Sign in' }).click();
  await signIn(page, adminPhone);
  const token = await page.evaluate(() => JSON.parse(sessionStorage.getItem('ons.session') ?? '{}').token as string);
  const adminApi = sessionCaller(token);
  const doctors = await adminApi.must(200, 'GET', '/api/v1/members/me/doctors');
  expect(doctors.items).toHaveLength(1);
  expect(doctors.items[0].full_name).toBe(doctorName);
  expect(doctors.items[0].council).toBe('SMC-KA');
  expect(doctors.items[0].has_login).toBe(true);   // "I am doctor 1" linked the admin to the record

  const evidence = await operator.must(201, 'POST', `/api/v1/admin/members/${memberId}/evidence`,
    { kind: 'OTHER', document_name: 'clinic.pdf', content_type: 'application/pdf', size_bytes: 1000 });
  const version = (await operator.must(200, 'GET', `/api/v1/admin/members/${memberId}`)).profile_version;
  await operator.must(200, 'POST', `/api/v1/admin/members/${memberId}/verification`, { decision: 'APPROVE',
    note: 'Checked', evidence_ids: [evidence.id], profile_version: version });
  await page.goto('/orders');
  await expect(page.getByRole('heading', { level: 1, name: 'Orders' })).toBeVisible();
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('ons_')));
  expectCleanNavigations(page);

  // A staff member accepts their invite in their own browser and signs in.
  const staffPhone = freshPhone();
  before = await markMessages(staffPhone);
  await adminApi.must(201, 'POST', '/api/v1/members/me/staff-invites',
    { role: 'CLINIC_STAFF', full_name: freshName('Desk'), phone: staffPhone });
  const staffLink = await latestLink(staffPhone, 'STAFF_INVITE', before);
  const staff = await browser.newContext();
  const staffPage = await staff.newPage();
  watchNavigations(staffPage);
  watchRequests(staffPage);
  expect(staffLink).toMatch(/^\/join\/oni_/);   // the backend still texts the old path form (joining/service.py)
  await staffPage.goto(staffLink);
  await expect(staffPage).toHaveURL(/\/join$/);
  await expect(staffPage.getByText(/as Clinic staff/)).toBeVisible();
  await staffPage.getByRole('button', { name: 'Accept and join' }).click();
  await expect(staffPage.getByRole('link', { name: 'Sign in' })).toBeVisible();
  expectTokenNeverInRequestUrls(staffPage, staffLink.slice('/join/'.length), { oldPathArrival: true });
  await signIn(staffPage, staffPhone);
  await expect(staffPage).toHaveURL(/\/orders$/);
  await expect(staffPage.getByText('Clinic staff')).toBeVisible();
  expectCleanNavigations(staffPage);

  // The links are used up: opening one again says so plainly.
  await staffPage.goto(staffLink);
  await expect(staffPage.getByRole('heading', { name: 'This link cannot be used' })).toBeVisible();
  await admin.close();
  await staff.close();
});
