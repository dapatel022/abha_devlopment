/**
 * Time in journeys: never wait real minutes. The browser's clock is Playwright's (`page.clock`); the server's idle
 * rule (B4, not built yet) will be tested by moving the session's `last_seen_at` back as the owner (results-check.sh
 * pattern) — PENDING plan B4/C2.
 */
import type { Page } from '@playwright/test';

/** Call before the page's first `goto`: the page's timers then run on a clock the test moves. */
export async function installClock(page: Page): Promise<void> {
  await page.clock.install();
}

/** The person does nothing for `minutes` (browser timers fire as they would). */
export async function idleFor(page: Page, minutes: number): Promise<void> {
  await page.clock.fastForward(minutes * 60_000);
}
