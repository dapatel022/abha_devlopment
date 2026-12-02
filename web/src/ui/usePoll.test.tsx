import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { setCredentialSource } from '../api/client';
import { isBackgroundRoute, usePoll, type BackgroundRoute } from './usePoll';

const ORDER = '3f1e2d3c-0000-4000-8000-000000000001';
let status = 200;
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.useFakeTimers();
  status = 200;
  fetchMock = vi.fn(async () => (status === 200
    ? new Response(JSON.stringify({ critical: 1 }), { status, headers: { 'Content-Type': 'application/json' } })
    : new Response(JSON.stringify({ detail: { code: 'X', message: 'm', field: null } }), { status, headers: { 'Content-Type': 'application/json' } })));
  vi.stubGlobal('fetch', fetchMock);
  setCredentialSource({ session: () => ({ token: 'ons_t', membershipId: null }), patient: () => null });
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
});
afterEach(() => { vi.unstubAllGlobals(); });

function Poller({ path, enabled = true, onData }: { path: BackgroundRoute; enabled?: boolean;
  onData?: (d: unknown, stopped: boolean) => void }) {
  const { data, stopped } = usePoll<{ critical: number }>(path, 60_000, { enabled });
  onData?.(data, stopped);
  return <p>{stopped ? 'stopped' : data ? `count ${data.critical}` : 'none'}</p>;
}

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

describe('usePoll', () => {
  test('use_poll_only_accepts_background_routes', () => {
    const fine: BackgroundRoute[] = ['/api/v1/orders/alert-counts', '/api/v1/lab/orders/alert-counts',
      `/api/v1/orders/${ORDER}/seq`, `/api/v1/lab/orders/${ORDER}/seq`];
    for (const p of fine) expect(isBackgroundRoute(p)).toBe(true);
    // A results read is a PERSON's review (ruling E-7) and the order list is audited: never a background read.
    // kills: widening BackgroundRoute to string (tsc then reports these @ts-expect-error lines as unused)
    // @ts-expect-error — not a background route
    const results: BackgroundRoute = '/api/v1/orders/x/results';
    // @ts-expect-error — the audited order list
    const list: BackgroundRoute = '/api/v1/orders';
    expect(isBackgroundRoute(results)).toBe(false);
    expect(isBackgroundRoute(list)).toBe(false);
    // The template type admits a slash inside the id; the runtime check does not.
    expect(isBackgroundRoute(`/api/v1/orders/${ORDER}/results/seq`)).toBe(false);
  });

  test('a_non_background_path_is_refused_at_run_time', () => {
    const bad = '/api/v1/orders/x/results/seq' as BackgroundRoute;
    expect(() => render(<Poller path={bad} />)).toThrow('not a background route');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test('polls_now_and_then_every_interval', async () => {
    const { container } = render(<Poller path="/api/v1/orders/alert-counts" />);
    await tick(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(container.textContent).toBe('count 1');
    await tick(60_000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[0]![0])).toBe('/api/v1/orders/alert-counts');
  });

  test('use_poll_pauses_when_hidden', async () => {
    let visibility = 'visible';
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
    render(<Poller path="/api/v1/orders/alert-counts" />);
    await tick(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    visibility = 'hidden';
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
    await tick(10 * 60_000);
    expect(fetchMock).toHaveBeenCalledTimes(1);   // kills: polling a hidden tab
    visibility = 'visible';
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
    await tick(0);
    expect(fetchMock).toHaveBeenCalledTimes(2);   // catches up at once when seen again
  });

  test('use_poll_stops_on_403_and_404', async () => {
    // kills: retrying a refused poll forever
    for (const code of [401, 403, 404]) {
      fetchMock.mockClear();
      status = code;
      const { container, unmount } = render(<Poller path={`/api/v1/orders/${ORDER}/seq`} />);
      await tick(0);
      expect(container.textContent).toBe('stopped');
      await tick(60 * 60_000);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      unmount();
    }
  });

  test('errors_back_off_doubling_up_to_5_minutes', async () => {
    status = 503;
    render(<Poller path="/api/v1/orders/alert-counts" />);
    await tick(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await tick(119_999);
    expect(fetchMock).toHaveBeenCalledTimes(1);   // 2 × 60 s after the first failure
    await tick(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await tick(240_000);
    expect(fetchMock).toHaveBeenCalledTimes(3);   // 4 × 60 s
    await tick(300_000);
    expect(fetchMock).toHaveBeenCalledTimes(4);   // capped at 5 minutes, not 8
    status = 200;
    await tick(300_000);
    expect(fetchMock).toHaveBeenCalledTimes(5);
    await tick(60_000);
    expect(fetchMock).toHaveBeenCalledTimes(6);   // success returns to the normal interval
  });

  test('disabled_polls_nothing', async () => {
    render(<Poller path="/api/v1/orders/alert-counts" enabled={false} />);
    await tick(10 * 60_000);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test('unmount_stops_polling', async () => {
    const { unmount } = render(<Poller path="/api/v1/orders/alert-counts" />);
    await tick(0);
    unmount();
    await tick(10 * 60_000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
