/**
 * Operator: the review queue and a decision (plan WEB A22a). A lab changes its webhook after approval → the change is
 * HELD; the operator's queue (`needs_review=true`, paged by `after`) lists it; the member view carries the approved
 * value and the held one; an approval sent with the version seen applies it — read back through the API.
 *
 * The browser half — the run's operator PERSON signing in and pressing Approve — is PENDING on plan task B6: there is
 * no `deactivate-operator-user` yet, so a run could never close the operator login it made (ledger ruling A7). Until
 * then this journey checks, against the live API with the harness's operator key, every field the pages read.
 */
import { expect, test } from '@playwright/test';
import { apiAs, makeLab, operator, type Json, type TestLab } from './support/world';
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

test('the operator approves it in the browser', async () => {
  test.fixme(true, 'needs plan task B6 (deactivate-operator-user): a run may not create an operator login it cannot close');
});
