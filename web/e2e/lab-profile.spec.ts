/**
 * The lab's profile and prices in the browser (plan WEB A18, W-10): the admin saves "Sat 22:00 to Sun 06:00", the
 * stored `opening_hours` are read back through GET /members/me as TWO slots, and after a reload the page shows ONE
 * overnight range. A price typed in rupees is stored as integer paise. The ABHA page shows the server's sentences.
 */
import { expect, test } from '@playwright/test';
import { expectAxeClean, expectCleanNavigations, watchNavigations } from './support/leaks';
import { apiAs, makeLab, signIn, teardown, type TestLab } from './support/world';

let lab: TestLab;
test.beforeAll(async () => { lab = await makeLab(); });
test.afterAll(async () => { await teardown(); });

test('an overnight range is saved as two slots and shown as one', async ({ page }) => {
  watchNavigations(page);
  await signIn(page, lab.adminPhone);
  await page.goto('/lab/profile');
  await expect(page.getByRole('heading', { name: 'Profile', level: 1 })).toBeVisible();
  await page.getByRole('button', { name: 'Add opening times' }).click();
  await page.getByLabel('Day (row 2)').selectOption('SAT');
  await page.getByLabel('Opens (row 2)').fill('22:00');
  await page.getByLabel('Closes (row 2)').fill('06:00');
  await expect(page.getByText('Sat 22:00 – Sun 06:00 (overnight)')).toBeVisible();
  await page.getByRole('button', { name: 'Save the changes' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Saved.' })).toBeVisible();

  const stored = await apiAs(lab).must(200, 'GET', '/api/v1/members/me');
  expect(stored.opening_hours).toEqual([{ day: 'MON', opens: '07:00', closes: '20:00' },
    { day: 'SAT', opens: '22:00', closes: '23:59' }, { day: 'SUN', opens: '00:00', closes: '06:00' }]);

  await page.reload();
  await expect(page.getByText('Sat 22:00 – Sun 06:00 (overnight)')).toBeVisible();
  await expect(page.getByText(/Sat 22:00 – 23:59/)).toHaveCount(0);
  await expectAxeClean(page);
  expectCleanNavigations(page);
});

test('a price typed in rupees is stored in paise; the ABHA page answers', async ({ page }) => {
  await signIn(page, lab.adminPhone);
  await page.goto('/lab/tests');
  const input = page.getByLabel('New price for Complete blood count (CBC) (₹)');
  await input.fill('312.75');
  await page.getByRole('button', { name: 'Save the price of Complete blood count (CBC)' }).click();
  await expect.poll(async () => {
    const list = await apiAs(lab).must(200, 'GET', '/api/v1/members/me/tests');
    return (list.items as Array<{ code: string; price_paise: number }>).find((i) => i.code === 'CBC')?.price_paise;
  }).toBe(31275);
  await expectAxeClean(page);

  await page.goto('/lab/abha');
  await expect(page.getByRole('heading', { name: 'ABHA', level: 1 })).toBeVisible();
  const readiness = await apiAs(lab).must(200, 'GET', '/api/v1/lab/abdm/readiness');
  for (const sentence of readiness.explanations as string[]) await expect(page.getByText(sentence)).toBeVisible();
});
