/**
 * What a journey may leave in the browser (Global Constraints): no patient data in storage, URLs, the title or the
 * console; tokens leave the address bar at once. These checks run against the real browser of a journey.
 */
import AxeBuilder from '@axe-core/playwright';
import { expect, type Page } from '@playwright/test';

/** Session keys the app may keep (each holds a token and a timestamp only). */
const ALLOWED_SESSION_KEYS = new Set(['ons.session', 'onp.link', 'onp.session', 'oni.invite', 'oni.claim']);
// Every token shape of the network, the patient session (onps_) and webhook secrets (whsec_) included (SEC-6).
const TOKEN = /(onps|onp|ons|oni|onk|onf|whsec)_[A-Za-z0-9_-]{4,}/;

interface Watch { navigations: string[]; problems: string[]; console: string[] }
const watches = new WeakMap<Page, Watch>();

/** A token is allowed in the address only on ARRIVAL by a texted link (scrubbed at once), never anywhere else. */
function arrivalWithToken(url: URL): boolean {
  return /^\/(join|claim-key)\/oni_[A-Za-z0-9_-]+$/.test(url.pathname)
    || (/^\/(join|claim-key)$/.test(url.pathname) && /^#oni_[A-Za-z0-9_-]+$/.test(url.hash))
    || (url.pathname === '/o' && /^#onp_[A-Za-z0-9_-]+$/.test(url.hash));
}

const requestUrls = new WeakMap<Page, Array<{ url: string; document: boolean }>>();

/** Records the URL of every request the page makes from now on (plan WEB B10, SEC-2). */
export function watchRequests(page: Page): void {
  const seen: Array<{ url: string; document: boolean }> = [];
  requestUrls.set(page, seen);
  page.on('request', (r) => { seen.push({ url: r.url(), document: r.resourceType() === 'document' }); });
}

/** No request's path or query carried `token` (a fragment is never sent). With `oldPathArrival`, the one document
 *  request of an old path-form link (`/join/oni_…`, texted before B10) is the only exception — never an API call. */
export function expectTokenNeverInRequestUrls(page: Page, token: string, opts: { oldPathArrival?: boolean } = {}): void {
  const seen = requestUrls.get(page);
  if (!seen) throw new Error('watchRequests(page) was not called');
  expect(seen.length).toBeGreaterThan(0);
  const carrying = seen.filter((r) => { const u = new URL(r.url); return `${u.pathname}${u.search}`.includes(token); });
  const allowed = carrying.filter((r) => opts.oldPathArrival && r.document && !new URL(r.url).pathname.startsWith('/api/'));
  expect(carrying.length - allowed.length, 'requests carrying the token in a path or query').toBe(0);
  expect(allowed.length).toBeLessThanOrEqual(1);
}

/** Starts recording every main-frame address and console line of the page. */
export function watchNavigations(page: Page): void {
  const watch: Watch = { navigations: [], problems: [], console: [] };
  watches.set(page, watch);
  page.on('framenavigated', (frame) => {
    if (frame !== page.mainFrame()) return;
    const url = new URL(frame.url());
    watch.navigations.push(url.pathname);
    if (TOKEN.test(frame.url()) && !arrivalWithToken(url)) {
      watch.problems.push(`a token in the address ${url.pathname.replace(TOKEN, '$1_…')}`);
    }
  });
  page.on('console', (msg) => { watch.console.push(msg.text()); });
}

/** No address carried a token except on arrival, and the address the page ends on carries none. */
export function expectCleanNavigations(page: Page): void {
  const watch = watches.get(page);
  if (!watch) throw new Error('watchNavigations(page) was not called');
  expect(watch.problems).toEqual([]);
  expect(TOKEN.test(page.url())).toBe(false);
}

/** Storage, cookies, title, address and console carry none of `secrets` (names, phones, codes, tokens). */
export async function expectNoPatientDataInBrowser(page: Page, secrets: string[]): Promise<void> {
  const seen = await page.evaluate(async () => {
    const session: Record<string, string> = {};
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const key = sessionStorage.key(i) ?? '';
      session[key] = sessionStorage.getItem(key) ?? '';
    }
    const dbs = 'databases' in indexedDB ? await indexedDB.databases() : [];
    return { session, local: localStorage.length, cookie: document.cookie, title: document.title,
      href: location.href, dbs: dbs.length };
  });
  expect(seen.local).toBe(0);
  expect(seen.cookie).toBe('');
  expect(seen.dbs).toBe(0);
  expect(Object.keys(seen.session).filter((k) => !ALLOWED_SESSION_KEYS.has(k))).toEqual([]);
  const consoleText = (watches.get(page)?.console ?? []).join('\n');
  const places = [JSON.stringify(seen.session), seen.title, seen.href, consoleText];
  const found = secrets.filter((s) => s.length >= 4 && places.some((p) => p.includes(s)));
  expect(found.map((s) => `a secret of length ${s.length}`)).toEqual([]);
  expect((await page.context().cookies()).length).toBe(0);
}

/** axe-core on the page as shown: no serious or critical WCAG 2.2 AA violation. */
export async function expectAxeClean(page: Page): Promise<void> {
  const result = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']).analyze();
  const bad = result.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
    .map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`);
  expect(bad).toEqual([]);
}
