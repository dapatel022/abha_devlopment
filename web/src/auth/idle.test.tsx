import { act, fireEvent, render, screen } from '@testing-library/react';
import { Outlet, type RouteObject } from 'react-router';
import { afterEach, beforeAll, beforeEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../api/types';
import { expectNoAxeViolations } from '../test/axe';
import { DOCTOR_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json, type SignedOut } from '../test/server';
import { IdleWarning } from './IdleWarning';
import { SessionProvider } from './SessionProvider';
import { SessionTimers } from './SessionTimers';

const MIN = 60_000;
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const poke = () => act(() => { fireEvent.pointerDown(document.body); });

// The Orders page's lazy chunk is loaded once with REAL timers: under host load its first import takes longer than the
// fake-time loop below allows (found on a loaded host, load average 11–17).
beforeAll(async () => { await import('../areas/clinic/ClinicArea'); }, 120_000);
beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: false }); });
afterEach(() => { vi.unstubAllGlobals(); });

function signedInServer() {
  storeSession({ membershipId: DOCTOR_M.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
    'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut),
  });
}

async function openOrders() {
  const utils = renderAt('/orders');
  // The page's area chunk loads lazily: advance in small steps until it is on screen (at most 2 s of fake time).
  for (let i = 0; i < 200 && !screen.queryByRole('heading', { name: 'Orders' }); i += 1) await tick(10);
  expect(screen.getByRole('heading', { name: 'Orders' })).toBeInTheDocument();
  return utils;
}

describe('idle sign-out', () => {
  test('signs_out_after_15_idle_minutes', async () => {
    const server = signedInServer();
    const { router } = await openOrders();
    await tick(15 * MIN - 2000);
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(0);
    await tick(3000);
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(1);
    expect(router.state.location.pathname).toBe('/sign-in');
    expect(sessionStorage.getItem('ons.session')).toBeNull();
  });

  test('activity_resets_the_clock', async () => {
    const server = signedInServer();
    await openOrders();
    await tick(14 * MIN);
    await poke();
    await tick(14 * MIN);
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(0);   // 28 minutes open, never 15 idle
    await tick(2 * MIN);
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(1);
  });

  test('warning_at_14_minutes_is_an_alertdialog_with_stay_signed_in', async () => {
    const server = signedInServer();
    await openOrders();
    await tick(14 * MIN - 2000);
    expect(screen.queryByRole('alertdialog')).toBeNull();
    await tick(3000);
    const dialog = screen.getByRole('alertdialog', { name: 'Are you still there?' });
    expect(dialog).toHaveTextContent('signed out');
    const stay = screen.getByRole('button', { name: 'Stay signed in' });
    expect(stay).toHaveFocus();
    act(() => { fireEvent.pointerDown(stay); fireEvent.click(stay); });
    expect(screen.queryByRole('alertdialog')).toBeNull();
    await tick(10 * MIN);
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(0);
  });

  test('warning_with_an_open_critical_alert_says_the_server_keeps_escalating', async () => {
    const { container } = render(<IdleWarning secondsLeft={42} onStay={() => {}} criticalOpen />);
    expect(screen.getByRole('alertdialog')).toHaveTextContent(/critical result.*keeps escalating/i);
    expect(screen.getByText(/42 seconds/)).toBeInTheDocument();
    vi.useRealTimers();
    await expectNoAxeViolations(container.ownerDocument.body);
  });

  test('without_a_critical_alert_the_warning_does_not_mention_one', () => {
    render(<IdleWarning secondsLeft={60} onStay={() => {}} criticalOpen={false} />);
    expect(screen.getByRole('alertdialog')).not.toHaveTextContent(/critical/i);
  });

  test('last_activity_stored_for_restore', async () => {
    signedInServer();
    await openOrders();
    const before = JSON.parse(sessionStorage.getItem('ons.session')!).lastActivityAt as number;
    await tick(MIN);
    await poke();
    const after = JSON.parse(sessionStorage.getItem('ons.session')!).lastActivityAt as number;
    expect(after - before).toBeGreaterThanOrEqual(MIN);   // a restored tab is judged by real activity (W-2)
  });
});

describe('keep-alive', () => {
  test('active_35_minutes_with_no_other_calls_stays_signed_in_on_the_server', async () => {
    // A fake server applying a 30-minute idle rule to the requests it sees.
    // kills: no keep-alive, or a keep-alive sent through a background route the server does not count
    storeSession({ membershipId: DOCTOR_M.id });
    let lastSeen = Date.now();
    let expired = false;
    const server = fakeServer({});
    server.on('GET /api/v1/auth/me', () => {
      if (Date.now() - lastSeen > 30 * MIN) expired = true;
      if (expired) return json(401, { detail: { code: 'INVALID_SESSION', message: 'x', field: null } });
      lastSeen = Date.now();
      return json(200, me([DOCTOR_M]));
    });
    const { router } = await openOrders();
    for (let minute = 1; minute <= 35; minute += 1) {
      await tick(MIN);
      await poke();
    }
    expect(expired).toBe(false);
    expect(router.state.location.pathname).toBe('/orders');
    expect(Date.now() - lastSeen).toBeLessThanOrEqual(5 * MIN);
    expect(server.called('GET /api/v1/auth/me').length).toBeGreaterThanOrEqual(7);   // start + one per 5 minutes
  });

  test('keep_alive_at_most_every_5_minutes', async () => {
    // kills: one /auth/me per event
    const server = signedInServer();
    await openOrders();
    const atStart = server.called('GET /api/v1/auth/me').length;
    for (let i = 0; i < 50; i += 1) { await tick(5_000); await poke(); }   // 250 s of constant activity
    expect(server.called('GET /api/v1/auth/me').length).toBe(atStart);
    await tick(60_000);
    await poke();
    expect(server.called('GET /api/v1/auth/me').length).toBe(atStart + 1);
  });

  test('no_keep_alive_without_activity', async () => {
    // kills: a timer-driven keep-alive that would hold an abandoned screen open
    const server = signedInServer();
    await openOrders();
    const atStart = server.called('GET /api/v1/auth/me').length;
    await tick(14 * MIN + 30_000);
    expect(server.called('GET /api/v1/auth/me').length).toBe(atStart);
  });

  test('not_used_on_patient_pages', async () => {
    const server = fakeServer({});
    renderAt('/o');
    await tick(0);
    for (let minute = 1; minute <= 20; minute += 1) { await tick(MIN); await poke(); }
    await tick(20 * MIN);
    expect(server.calls).toHaveLength(0);           // no /auth/me, no sign-out
    expect(screen.queryByRole('alertdialog')).toBeNull();
  });

  test('timers_render_nothing_until_the_warning', async () => {
    signedInServer();
    const table: RouteObject[] = [{ element: <SessionProvider><Outlet /></SessionProvider>,
      children: [{ path: '/t', element: <div data-testid="t"><SessionTimers /></div> }] }];
    renderAt('/t', table);
    await tick(0);
    expect(screen.getByTestId('t')).toBeEmptyDOMElement();
  });

  test('idle_sign_out_keeps_a_safe_return_path_and_says_why', async () => {
    // web review r1, Y-11 / UX-10: lands on sign-in WITH the reason and a way back to the same page.
    signedInServer();
    const { router } = await openOrders();
    await tick(15 * MIN + 2000);
    expect(router.state.location.pathname).toBe('/sign-in');
    const params = new URLSearchParams(router.state.location.search);
    expect(params.get('next')).toBe('/orders');
    expect(params.get('why')).toBe('idle');
    for (let i = 0; i < 50 && !screen.queryByText(/signed out after 15 minutes without activity/); i += 1) await tick(10);
    expect(screen.getByText(/signed out after 15 minutes without activity/)).toBeInTheDocument();
  });

  test('idle_warning_says_unsaved_typing_is_lost', () => {
    render(<IdleWarning secondsLeft={30} onStay={() => {}} criticalOpen={false} />);
    expect(screen.getByRole('alertdialog')).toHaveTextContent(/not sent will be lost|will be lost/);
  });

  test('orders_list_with_a_critical_result_makes_the_idle_warning_say_so', async () => {
    // web review r1, UX-27: the warning's critical sentence must be reachable (a page tells the shell).
    const server = signedInServer();
    server.on('GET /api/v1/orders', (c) => json(200, { items: [], total: c.url.includes('critical=true') ? 2 : 0,
      limit: 50, offset: 0 } satisfies Schemas['OrderPage']));
    await openOrders();
    await tick(14 * MIN + 1000);
    expect(screen.getByRole('alertdialog')).toHaveTextContent(/critical result.*keeps escalating/i);
  });
});
