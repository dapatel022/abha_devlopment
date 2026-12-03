/**
 * Operator: the review queue and a decision (plan WEB A22a). A lab changes its webhook after approval → the change is
 * HELD; the operator's queue (`needs_review=true`, paged by `after`) lists it; the member view carries the approved
 * value and the held one; an approval sent with the version seen applies it — read back through the API.
 *
 * The browser half (plan WEB C4, with B6): the run's operator PERSON (web-e2e.sh: one per run, deactivated at the end)
 * finds a second held webhook change on the member's page, old → new, and approves it in the page — read back.
 */
import { expect, test } from '@playwright/test';
import { expectAxeClean } from './support/leaks';
import { apiAs, asOperatorPerson, makeLab, operator, type Json, type TestLab } from './support/world';
import { teardown } from './support/world';

test.describe.configure({ mode: 'serial' });
let lab: TestLab;
test.beforeAll(async () => { lab = await makeLab(); });
test.afterAll(async () => { await teardown(); });

const NEW_HOOK = 'https://lab-new.example/hooks';

async function inQueue(id: string): Promise<{ pages: number; row: Json | null }> {
  let after: string | null = null;
  for (let pages = 1; pages <= 200; pages += 1) {
    const q = `needs_review=true&kind=LAB${after ? `&after=${encodeURIComponent(after)}` : ''}`;
    const page = await operator.must(200, 'GET', `/api/v1/admin/members?${q}`);
    const row = (page.items as Json[]).find((m) => m.id === id) ?? null;
    if (row || !page.next_after) return { pages, row };
    after = String(page.next_after);
  }
  return { pages: 200, row: null };
}

test('a held webhook change: in the queue, shown old → new, applied by an approval with the version seen', async () => {
  await apiAs(lab).must(200, 'PATCH', '/api/v1/members/me', { webhook_url: NEW_HOOK });
  const { row } = await inQueue(lab.id);
  expect(row).not.toBeNull();
  expect(Object.keys(row!).sort()).toEqual(['channel_confirmed', 'created_at', 'id', 'kind', 'legal_name', 'suspended',
    'verification_status']);

  const view = await operator.must(200, 'GET', `/api/v1/admin/members/${lab.id}`);
  expect(view.profile.webhook_url ?? null).toBeNull();          // approved value (none yet)
  expect(view.profile.pending_webhook_url).toBe(NEW_HOOK);      // held value
  expect(typeof view.profile_version).toBe('number');
  expect(Array.isArray(view.evidence)).toBe(true);

  // A decision on an OLD version is refused (what the page's re-read rests on).
  const stale = await operator.call('POST', `/api/v1/admin/members/${lab.id}/verification`, { decision: 'APPROVE',
    note: 'Web e2e: held webhook checked', evidence_ids: [view.evidence[0].id], profile_version: view.profile_version - 1 });
  expect(stale.status).toBe(409);
  expect(stale.body.detail.code).toBe('PROFILE_CHANGED');

  await operator.must(200, 'POST', `/api/v1/admin/members/${lab.id}/verification`, { decision: 'APPROVE',
    note: 'Web e2e: held webhook checked', evidence_ids: [view.evidence[0].id], profile_version: view.profile_version });
  const after = await operator.must(200, 'GET', `/api/v1/admin/members/${lab.id}`);
  expect(after.profile.webhook_url).toBe(NEW_HOOK);
  expect(after.profile.pending_webhook_url ?? null).toBeNull();
});

test('the operator approves a held change in the browser', async ({ page }) => {
  const NEWER = 'https://lab-newer.example/hooks';
  await apiAs(lab).must(200, 'PATCH', '/api/v1/members/me', { webhook_url: NEWER });
  await asOperatorPerson(page);
  await page.goto(`/operator/members/${lab.id}`);
  await expect(page.getByText(NEW_HOOK).first()).toBeVisible();       // approved, in use
  await expect(page.getByText(NEWER).first()).toBeVisible();          // held, waiting
  await expectAxeClean(page);
  await page.getByRole('group', { name: 'Evidence this decision rests on' }).getByRole('checkbox').first().check();
  await page.getByRole('radio', { name: 'Approve' }).check();
  await page.getByLabel(/Note for the record/).fill('Web e2e: held webhook checked in the browser');
  await page.getByRole('button', { name: 'Record the decision' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Yes, record it' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Decision recorded.' })).toBeVisible();
  const after = await operator.must(200, 'GET', `/api/v1/admin/members/${lab.id}`);
  expect(after.profile.webhook_url).toBe(NEWER);
  expect(after.profile.pending_webhook_url ?? null).toBeNull();
});
