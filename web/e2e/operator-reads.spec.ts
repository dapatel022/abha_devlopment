/**
 * The operator routes whose answers are plain dicts (typed by hand in src/api/admin-types.ts — WD-6's risk) read LIVE
 * with the harness's operator key (plan WEB A23, A24): each answer carries exactly the fields the pages read. With
 * ABDM switched off (the dev default) the ABDM reads still answer. The browser half (plan WEB C4, with B6): the run's
 * operator PERSON opens the critical-alerts, ABDM and text-status pages — each renders and is axe clean.
 */
import { expect, test } from '@playwright/test';
import { expectAxeClean } from './support/leaks';
import { asOperatorPerson, operator, teardown, type Json } from './support/world';

test.afterAll(async () => { await teardown(); });

const keysOf = (o: Json) => Object.keys(o).sort();

test('critical alerts and the ABDM reads answer with the fields the pages read', async () => {
  const alerts = await operator.must(200, 'GET', '/api/v1/admin/critical-alerts');
  expect(Array.isArray(alerts.items)).toBe(true);
  for (const a of alerts.items as Json[]) expect(keysOf(a)).toEqual(['kind', 'order_id', 'reason', 'since']);

  const status = await operator.must(200, 'GET', '/api/v1/admin/abdm/status');
  expect(keysOf(status)).toEqual(['callback_token_verify', 'clock_skew', 'dropped_last_24h', 'enabled', 'environment',
    'host_db_clock_gap_seconds', 'hosts', 'requests', 'waiting_publications']);

  for (const st of ['FAILED', 'NO_ANSWER', 'DROPPED_BY_GATE', 'EXPIRED_THROTTLED']) {
    const page = await operator.must(200, 'GET', `/api/v1/admin/abdm/requests?status=${st}`);
    expect(keysOf(page)).toEqual(['items', 'total']);
    for (const r of page.items as Json[]) {
      expect(keysOf(r)).toEqual(['attempts', 'created_at', 'error_action', 'error_code', 'facility_id', 'http_status', 'id',
        'last_error', 'op', 'order_id', 'retry_of_request_id', 'sent_at', 'status']);
    }
  }
  for (const st of ['DROPPED', 'FAILED']) {
    const page = await operator.must(200, 'GET', `/api/v1/admin/abdm/callbacks?status=${st}`);
    for (const c of page.items as Json[]) {
      expect(keysOf(c)).toEqual(['attempts', 'drop_reason', 'facility_header', 'id', 'kind', 'last_error', 'received_at',
        'request_id', 'response_request_id', 'status']);
    }
  }
  const labs = await operator.must(200, 'GET', '/api/v1/admin/abdm/labs');
  for (const l of (labs.items as Json[]).slice(0, 20)) {
    expect(keysOf(l)).toEqual(['bridge_checked_at', 'bridge_is_hip', 'dpa_recorded', 'facility_id', 'hfr_id_conflict',
      'hip_name_set', 'member_id', 'missing', 'ready']);
  }
  const withdrawn = await operator.must(200, 'GET', '/api/v1/admin/abdm/linked-then-withdrawn');
  for (const r of withdrawn.items as Json[]) {
    expect(keysOf(r)).toEqual(['at', 'care_context_id', 'lab_id', 'order_id', 'root_report_id', 'withdrawal_reason']);
  }
  const declined = await operator.must(200, 'GET', '/api/v1/admin/abdm/declined-after-link');
  for (const r of declined.items as Json[]) expect(keysOf(r)).toEqual(['at', 'care_context_id', 'lab_id', 'order_id']);
  // An exact-keys check over an empty list checks nothing: say how many rows each list had (web review r1, API-22).
  // With ABDM off on the dev database these lists are usually empty — the shapes are then checked by the unit tests'
  // typed fixtures only.
  const counts = { withdrawn: (withdrawn.items as Json[]).length, declined: (declined.items as Json[]).length,
    labs: (labs.items as Json[]).length };
  test.info().annotations.push({ type: 'rows checked', description: JSON.stringify(counts) });
  process.stdout.write(`operator-reads: rows checked ${JSON.stringify(counts)}\n`);
});

test('the operator reads them in the browser', async ({ page }) => {
  await asOperatorPerson(page);
  for (const [path, heading] of [['/operator/critical-alerts', 'Critical alerts'], ['/operator/abdm', 'ABDM'],
    ['/operator/texts', 'Texts']] as const) {
    await page.goto(path);
    await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible();
    await expect(page.getByText(/We could not reach the service|Something went wrong on our side/)).toHaveCount(0);
    await expectAxeClean(page);
  }
});
