/**
 * The first journey (plan WEB A7): a clinic doctor signs in on the real page against the real API and worker and
 * lands on Orders; the served page carries the agreed security headers and per-path caching; the API answers no other
 * origin; only the session key is in storage; no token ever sat in the address; axe finds nothing serious.
 */
import { expect, test } from '@playwright/test';
import { SECURITY_HEADERS } from '../src/security-headers';
import { expectAxeClean, expectCleanNavigations, expectNoPatientDataInBrowser, watchNavigations } from './support/leaks';
import { remembered } from './support/secrets';
import { API_BASE, makeClinic, signIn, teardown, type TestClinic } from './support/world';

test.describe.configure({ mode: 'serial' });

let clinic: TestClinic;

test.beforeAll(async () => { clinic = await makeClinic(); });
test.afterAll(async () => { await teardown(); });

test('a clinic doctor signs in and lands on Orders', async ({ page, request }) => {
  watchNavigations(page);
  const first = await page.goto('/sign-in');
  expect(first).not.toBeNull();
  const headers = first!.headers();
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) expect(headers[name.toLowerCase()]).toBe(value);
  expect(headers['cache-control']).toBe('no-store');

  const script = await page.locator('script[type="module"][src^="/assets/"]').first().getAttribute('src');
  expect(script).toMatch(/^\/assets\/.+\.js$/);
  const asset = await request.get(script!);
  expect(asset.status()).toBe(200);
  expect(asset.headers()['cache-control']).toBe('public, max-age=31536000, immutable');
  expect(asset.headers()['content-security-policy']).toBe(SECURITY_HEADERS['Content-Security-Policy']);

  await signIn(page, clinic.doctorPhone);
  await expect(page).toHaveURL(/\/orders$/);
  await expect(page.getByRole('heading', { level: 1, name: 'Orders' })).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'Main menu' }).getByRole('link', { name: 'Shortlist' }))
    .toBeVisible();

  const keys = await page.evaluate(() => Object.keys(sessionStorage));
  expect(keys).toEqual(['ons.session']);
  await expectNoPatientDataInBrowser(page, remembered().filter((s) => !s.startsWith('ons_')));
  expectCleanNavigations(page);
  await expectAxeClean(page);
});

test('the API gives no other origin access (no CORS)', async () => {
  const simple = await fetch(`${API_BASE}/api/v1/catalogue/tests?limit=1`, { headers: { Origin: 'https://evil.example' } });
  expect(simple.headers.get('access-control-allow-origin')).toBeNull();
  const preflight = await fetch(`${API_BASE}/api/v1/auth/me`, { method: 'OPTIONS', headers: {
    Origin: 'https://evil.example', 'Access-Control-Request-Method': 'GET',
    'Access-Control-Request-Headers': 'authorization' } });
  expect(preflight.headers.get('access-control-allow-origin')).toBeNull();
  expect(preflight.headers.get('access-control-allow-headers')).toBeNull();
});

// PENDING plan B8 (W-5): the API does not send Cache-Control: no-store on its JSON answers yet.
test.fixme('every /api/v1 answer carries Cache-Control: no-store (needs B8)', async ({ request }) => {
  const answer = await request.get('/api/v1/catalogue/tests?limit=1');
  expect(answer.headers()['cache-control']).toBe('no-store');
});
