import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { api, resetServerClock, serverNow, setCredentialSource } from './client';

const FAST = 31 * 60_000;

describe('server time (web review r1, Y-5)', () => {
  beforeEach(() => {
    resetServerClock();
    setCredentialSource({ session: () => null, patient: () => null });
  });
  afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); resetServerClock(); });

  test('without_any_answer_server_time_is_the_device_clock', () => {
    vi.useFakeTimers({ now: Date.parse('2026-12-03T08:00:00Z') });
    expect(serverNow()).toBe(Date.parse('2026-12-03T08:00:00Z'));
  });

  test('a_phone_31_minutes_fast_reads_server_time_from_the_date_header', async () => {
    const real = Date.parse('2026-12-03T08:00:00Z');
    vi.useFakeTimers({ now: real + FAST, toFake: ['Date'] });
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200,
      headers: { Date: new Date(real).toUTCString() } })));
    await api('GET', '/api/v1/health-check', { auth: 'none' });
    // kills: serverNow() returning Date.now() (the phone's clock).
    expect(Math.abs(serverNow() - real)).toBeLessThan(1500);
  });

  test('the_median_of_recent_answers_ignores_one_odd_header', async () => {
    const real = Date.parse('2026-12-03T08:00:00Z');
    vi.useFakeTimers({ now: real, toFake: ['Date'] });
    const dates = [real, real, real + 3_600_000, real];
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200,
      headers: { Date: new Date(dates.shift() ?? real).toUTCString() } })));
    for (let i = 0; i < 4; i += 1) await api('GET', '/api/v1/x', { auth: 'none' });
    expect(Math.abs(serverNow() - real)).toBeLessThan(1500);
  });

  test('an_unreadable_date_header_changes_nothing', async () => {
    const real = Date.parse('2026-12-03T08:00:00Z');
    vi.useFakeTimers({ now: real, toFake: ['Date'] });
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200, headers: { Date: 'not a date' } })));
    await api('GET', '/api/v1/x', { auth: 'none' });
    expect(serverNow()).toBe(real);
  });
});
