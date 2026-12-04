/** Web review round 2 (Z-5, UX2-6, UX2-7, UX2-20): the lab's banner links to the orders it counts and never sends a
 *  person to "the clinic" of an order that has none; the clinic's Orders page announces its critical count once. */
import { act, screen, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../api/types';
import { DOCTOR_M, LSTAFF_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json, type Handler, type SignedOut } from '../test/server';

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeAll(async () => {
  await import('../areas/clinic/ClinicArea');
  await import('../areas/lab/LabArea');
}, 120_000);
beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: false }); });
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

function signedIn(m: typeof DOCTOR_M, handlers: Record<string, Handler>) {
  storeSession({ membershipId: m.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([m])),
    'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut),
    ...handlers,
  });
}

async function open(path: string) {
  const utils = renderAt(path);
  for (let i = 0; i < 300 && !screen.queryByRole('heading', { level: 1 }); i += 1) await tick(10);
  await tick(50);
  return utils;
}

const EMPTY_LAB_PAGE = { items: [], total: 0, limit: 50, offset: 0 } satisfies Schemas['LabOrderPage'];

describe('round 2 banners', () => {
  test('lab_banner_critical_link_opens_only_the_critical_orders', async () => {
    signedIn(LSTAFF_M, {
      'GET /api/v1/lab/orders/alert-counts': () => json(200, { new_orders: 2, critical_open: 1, overdue: 3 } satisfies Schemas['LabAlertCounts']),
      'GET /api/v1/lab/orders': () => json(200, EMPTY_LAB_PAGE),
    });
    await open('/lab/orders');
    const banner = screen.getByRole('region', { name: 'Alerts' });
    expect(within(banner).getByRole('link', { name: 'Show the orders with an open critical result' }))
      .toHaveAttribute('href', '/lab/orders?critical=1');
    expect(within(banner).getByRole('link', { name: 'Show the overdue orders' })).toHaveAttribute('href', '/lab/orders?overdue=1');
    expect(within(banner).getByRole('link', { name: 'Show the new orders' })).toHaveAttribute('href', '/lab/orders?status=SENT');
  });

  test('lab_banner_never_says_clinic_for_no_doctor', async () => {
    // The counts do not say whether an order has a clinic: the words never send the lab to "the clinic" of a family
    // app's order (no doctor, no clinic — the lab phones the patient).
    signedIn(LSTAFF_M, {
      'GET /api/v1/lab/orders/alert-counts': () => json(200, { new_orders: 0, critical_open: 1, overdue: 0 } satisfies Schemas['LabAlertCounts']),
      'GET /api/v1/lab/orders': () => json(200, EMPTY_LAB_PAGE),
    });
    await open('/lab/orders');
    const banner = screen.getByRole('region', { name: 'Alerts' });
    expect(banner).toHaveTextContent('1 critical result not acknowledged yet — open the order: it says whom to phone now');
    expect(banner.textContent).not.toMatch(/clinic/i);
  });

  test('clinic_orders_page_announces_its_critical_count_once', async () => {
    signedIn(DOCTOR_M, {
      'GET /api/v1/orders/alert-counts': () => json(200, { critical_unacknowledged: 1, attention: 0 } satisfies Schemas['AlertCounts']),
      'GET /api/v1/orders': () => json(200, { items: [], total: 1, limit: 1, offset: 0 } satisfies Schemas['OrderPage']),
    });
    await open('/orders');
    await tick(100);
    const live = [...document.querySelectorAll('[role="alert"], [aria-live="assertive"]')]
      .filter((e) => /critical/i.test(e.textContent ?? ''));
    expect(live).toHaveLength(1);                     // the shell's announcer only
    expect(document.querySelector('.critical-count')).toHaveTextContent('1 order has a critical result nobody has acknowledged');
  });
});
