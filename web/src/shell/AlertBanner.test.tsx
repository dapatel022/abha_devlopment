/** Plan WEB C2: the background banner — count-only, patient-free, unaudited routes (B3) every 60 s while the tab is
 *  visible; a non-dismissable clinic alert linking to the critical orders; the lab's three counts; announcements only
 *  when a count RISES; the idle warning knows a critical result is open. */
import { act, screen, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../api/types';
import { expectNoAxeViolations } from '../test/axe';
import { CADMIN_M, DOCTOR_M, LSTAFF_M, OPERATOR_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json, refusal, type Handler, type SignedOut } from '../test/server';

const SEC = 1000;
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const CLINIC_COUNTS = 'GET /api/v1/orders/alert-counts';
const LAB_COUNTS = 'GET /api/v1/lab/orders/alert-counts';

beforeAll(async () => {
  await import('../areas/clinic/ClinicArea');
  await import('../areas/lab/LabArea');
}, 120_000);
beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: false }); });
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
});

function clinicCounts(c: number, a = 0) {
  return json(200, { critical_unacknowledged: c, attention: a } satisfies Schemas['AlertCounts']);
}
function labCounts(n: number, c: number, o: number) {
  return json(200, { new_orders: n, critical_open: c, overdue: o } satisfies Schemas['LabAlertCounts']);
}

function signedIn(m: typeof DOCTOR_M, handlers: Record<string, Handler>) {
  storeSession({ membershipId: m.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([m])),
    'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut),
    ...handlers,
  });
}

/** A page inside the signed-in shell for each kind of member (the banner is the shell's, not the page's). */
const HOME: Record<string, string> = { [DOCTOR_M.id]: '/orders', [CADMIN_M.id]: '/orders', [LSTAFF_M.id]: '/lab/orders',
  [OPERATOR_M.id]: '/operator/review' };

async function open(path: string) {
  const utils = renderAt(path);
  for (let i = 0; i < 300 && !screen.queryByRole('heading', { level: 1 }); i += 1) await tick(10);
  await tick(50);
  return utils;
}

describe('clinic banner', () => {
  test('poll_uses_only_the_count_routes', async () => {
    const server = signedIn(DOCTOR_M, { [CLINIC_COUNTS]: () => clinicCounts(0) });
    await open(HOME[DOCTOR_M.id]!);
    const opened = server.calls.length;
    await tick(3 * 60 * SEC);
    // After the page's own reads on open, every call is the count route: never a list, an order or results.
    const later = server.calls.slice(opened).map((c) => `${c.method} ${c.url}`);
    expect(later.length).toBeGreaterThanOrEqual(3);
    expect(new Set(later)).toEqual(new Set([CLINIC_COUNTS]));
    expect(server.called(CLINIC_COUNTS).every((c) => c.headers.get('Authorization')?.startsWith('Bearer '))).toBe(true);
  });

  test('clinic_banner_is_a_non_dismissable_alert_with_a_link_to_critical_orders', async () => {
    signedIn(DOCTOR_M, { [CLINIC_COUNTS]: () => clinicCounts(2, 5) });
    await open(HOME[DOCTOR_M.id]!);
    const banner = screen.getByRole('region', { name: 'Alerts' });
    expect(banner).toHaveTextContent('2 critical results not acknowledged');
    expect(within(banner).getByRole('link', { name: 'Show the orders with a critical result' }))
      .toHaveAttribute('href', '/orders?critical=1');
    expect(banner).toHaveTextContent('5 orders need attention');
    // No way to close it: it goes only when the counts go.
    expect(within(banner).queryByRole('button')).toBeNull();
  });

  test('banner_has_counts_only', async () => {
    signedIn(DOCTOR_M, { [CLINIC_COUNTS]: () => clinicCounts(1, 1) });
    await open(HOME[DOCTOR_M.id]!);
    const banner = screen.getByRole('region', { name: 'Alerts' });
    // Numbers and fixed words: nothing from an order (no name, no reference, no test).
    expect(banner.textContent?.replace(/\d+/g, '#')).toBe(
      '# critical result not acknowledgedShow the orders with a critical result# order needs attentionShow the orders');
  });

  test('banner_announces_only_when_a_count_rises', async () => {
    let critical = 1;
    let attention = 0;
    signedIn(DOCTOR_M, { [CLINIC_COUNTS]: () => clinicCounts(critical, attention) });
    await open(HOME[DOCTOR_M.id]!);
    const announcer = screen.getByTestId('alert-announcer-critical');
    expect(announcer).toHaveAttribute('role', 'alert');
    expect(announcer).toHaveTextContent('1 critical result not acknowledged');
    const seen: string[] = [];
    const watcher = new MutationObserver(() => seen.push(announcer.textContent ?? ''));
    watcher.observe(announcer, { childList: true, subtree: true, characterData: true });
    await tick(60 * SEC);             // same count: nothing announced again
    await tick(60 * SEC);
    expect(seen).toEqual([]);
    watcher.disconnect();
    attention = 2;
    await tick(60 * SEC);             // another count rises: said politely; the unchanged critical count is not said again
    expect(screen.getByTestId('alert-announcer')).toHaveTextContent('2 orders need attention');
    expect(announcer).toHaveTextContent('');
    critical = 0;
    await tick(60 * SEC);             // a fall is not announced (the text stays empty)
    expect(announcer).toHaveTextContent('');
    expect(screen.getByTestId('alert-announcer')).toHaveTextContent('');
    critical = 3;
    await tick(60 * SEC);             // a rise is
    expect(announcer).toHaveTextContent('3 critical results not acknowledged');
  });

  test('critical_orders_link_opens_the_list_filtered', async () => {
    signedIn(DOCTOR_M, {
      [CLINIC_COUNTS]: () => clinicCounts(1),
      'GET /api/v1/orders': () => json(200, { items: [], total: 0, limit: 25, offset: 0 } satisfies Schemas['OrderPage']),
    });
    const { router } = await open(HOME[DOCTOR_M.id]!);
    expect(screen.getByRole('checkbox', { name: /critical/i })).not.toBeChecked();
    await act(async () => { await router.navigate('/orders?critical=1'); });
    for (let i = 0; i < 100 && !screen.queryByRole('heading', { name: 'Orders' }); i += 1) await tick(10);
    expect(screen.getByRole('checkbox', { name: /critical/i })).toBeChecked();
  });
});

describe('lab banner', () => {
  test('lab_banner_shows_new_critical_overdue_counts', async () => {
    const server = signedIn(LSTAFF_M, { [LAB_COUNTS]: () => labCounts(3, 1, 2) });
    await open(HOME[LSTAFF_M.id]!);
    const banner = screen.getByRole('region', { name: 'Alerts' });
    expect(banner).toHaveTextContent('3 new orders waiting for your lab');
    expect(banner).toHaveTextContent('1 critical result not acknowledged yet — open the order: it says whom to phone now');
    expect(banner).toHaveTextContent('2 reports overdue');
    expect(within(banner).getByRole('link', { name: 'Show the new orders' })).toHaveAttribute('href', '/lab/orders?status=SENT');
    expect(server.called(CLINIC_COUNTS)).toHaveLength(0);
  });

  test('nothing_to_say_shows_no_banner', async () => {
    signedIn(LSTAFF_M, { [LAB_COUNTS]: () => labCounts(0, 0, 0) });
    await open(HOME[LSTAFF_M.id]!);
    expect(screen.queryByRole('region', { name: 'Alerts' })).toBeNull();
  });
});

describe('when the poll stops or waits', () => {
  test('poll_stops_on_403', async () => {
    const server = signedIn(CADMIN_M, { [CLINIC_COUNTS]: () => refusal(403, 'MEMBER_NOT_APPROVED', 'Not yet') });
    await open(HOME[CADMIN_M.id]!);
    await tick(10 * 60 * SEC);
    expect(server.called(CLINIC_COUNTS)).toHaveLength(1);
  });

  test('operator_never_polls', async () => {
    const server = signedIn(OPERATOR_M, {});
    await open(HOME[OPERATOR_M.id]!);
    await tick(3 * 60 * SEC);
    expect(server.calls.filter((c) => c.path.includes('alert-counts'))).toEqual([]);
  });

  test('poll_pauses_when_hidden', async () => {
    const server = signedIn(DOCTOR_M, { [CLINIC_COUNTS]: () => clinicCounts(0) });
    await open(HOME[DOCTOR_M.id]!);
    const before = server.called(CLINIC_COUNTS).length;
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    await tick(5 * 60 * SEC);
    expect(server.called(CLINIC_COUNTS)).toHaveLength(before);
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
    await tick(50);
    expect(server.called(CLINIC_COUNTS).length).toBe(before + 1);
  });
});

describe('idle and the server limit', () => {
  test('idle_warning_knows_a_critical_is_open', async () => {
    // Only the banner knows: the page on screen reads no critical count of its own here (its read is refused).
    signedIn(DOCTOR_M, { [CLINIC_COUNTS]: () => clinicCounts(1) });
    await open(HOME[DOCTOR_M.id]!);
    await tick(14 * 60 * SEC + 2 * SEC);
    const warning = screen.getByRole('alertdialog');
    expect(warning).toHaveTextContent(/A critical result is still open/);
  });

  test('background_polls_never_keep_the_browser_session_alive', async () => {
    const server = signedIn(DOCTOR_M, { [CLINIC_COUNTS]: () => clinicCounts(0) });
    const { router } = await open(HOME[DOCTOR_M.id]!);
    await tick(15 * 60 * SEC + 2 * SEC);
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(1);
    expect(router.state.location.pathname).toBe('/sign-in');
  });

  test('a_server_ended_session_lands_on_sign_in_with_the_reason_and_no_patient_data', async () => {
    // B4: only background polls ran for 31 minutes — the server's idle limit ended the session; the next answer is 401.
    let ended = false;
    signedIn(DOCTOR_M, { [CLINIC_COUNTS]: () => (ended ? refusal(401, 'INVALID_SESSION', 'Session missing, expired or '
      + 'signed out') : clinicCounts(1)) });
    const { router } = await open(HOME[DOCTOR_M.id]!);
    expect(screen.getByRole('region', { name: 'Alerts' })).toBeInTheDocument();
    ended = true;
    await tick(61 * SEC);
    expect(router.state.location.pathname).toBe('/sign-in');
    expect(screen.getByRole('status')).toHaveTextContent(/Your session ended on the server/);
    expect(screen.queryByRole('region', { name: 'Alerts' })).toBeNull();
    expect(sessionStorage.getItem('ons.session')).toBeNull();
  });

  test('alert_banner_is_axe_clean', async () => {
    vi.useRealTimers();
    signedIn(LSTAFF_M, { [LAB_COUNTS]: () => labCounts(1, 1, 1) });
    const { container } = renderAt(HOME[LSTAFF_M.id]!);
    await screen.findByRole('region', { name: 'Alerts' });
    await expectNoAxeViolations(container);
  });
});
