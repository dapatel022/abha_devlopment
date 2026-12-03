/**
 * Time in journeys: never wait real minutes. The browser's clock is Playwright's (`page.clock`); the server's idle
 * rule (B4: 30 minutes without an ordinary request) is tested by moving the session's `last_seen_at` back as the owner
 * (results-check.sh pattern) — plan WEB C2.
 */
import { createHash } from 'node:crypto';
import type { Page } from '@playwright/test';
import { ownerSql } from './world';

/** Call before the page's first `goto`: the page's timers then run on a clock the test moves. */
export async function installClock(page: Page): Promise<void> {
  await page.clock.install();
}

/** The person does nothing for `minutes` (browser timers fire as they would). */
export async function idleFor(page: Page, minutes: number): Promise<void> {
  await page.clock.fastForward(minutes * 60_000);
}

/** The session this page holds (`ons.session`), as the server stores it (`people/service.py:hash_session_token`). */
export async function sessionTokenOf(page: Page): Promise<string> {
  return page.evaluate(() => String((JSON.parse(sessionStorage.getItem('ons.session') ?? '{}') as { token?: unknown })
    .token ?? ''));
}

/** B4: the server last saw this session `minutes` ago (owner SQL; the DATABASE clock). Returns the rows changed. */
export async function serverLastSeenAgo(token: string, minutes: number): Promise<string> {
  const hash = createHash('sha256').update(token, 'utf8').digest('hex');
  return ownerSql(`WITH moved AS (UPDATE user_sessions SET last_seen_at = now() - make_interval(mins => ${Math.trunc(minutes)}) `
    + `WHERE token_hash = '${hash}' RETURNING 1) SELECT count(*) FROM moved`);
}
