import { act, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { ApiError } from '../api/errors';
import { useApi, type ApiState } from './useApi';

function Probe<T>({ load, onState, isEmpty, dep = 1, keep }: { load: (s: AbortSignal) => Promise<T>;
  onState: (s: ApiState<T>) => void; isEmpty?: (d: T) => boolean; dep?: number; keep?: boolean }) {
  const s = useApi(load, [dep], { ...(isEmpty ? { isEmpty } : {}), ...(keep === undefined ? {} : { keepOnReload: keep }) });
  onState(s);
  return <p>{s.state}</p>;
}

describe('useApi', () => {
  test('loading_then_ready', async () => {
    const states: string[] = [];
    render(<Probe load={async () => ({ items: [1] })} onState={(s) => states.push(s.state)} />);
    expect(await screen.findByText('ready')).toBeInTheDocument();
    expect(states[0]).toBe('loading');
  });

  test('empty_lists_are_empty', async () => {
    render(<Probe load={async () => ({ items: [], total: 0 })} onState={() => {}} />);
    expect(await screen.findByText('empty')).toBeInTheDocument();
    render(<Probe load={async () => []} onState={() => {}} />);
    await waitFor(() => expect(screen.getAllByText('empty')).toHaveLength(2));
  });

  test('a_custom_empty_rule', async () => {
    render(<Probe load={async () => ({ n: 0 })} isEmpty={(d) => d.n === 0} onState={() => {}} />);
    expect(await screen.findByText('empty')).toBeInTheDocument();
  });

  test('errors_are_kept_as_api_errors', async () => {
    let last: ApiState<unknown> | undefined;
    render(<Probe load={async () => { throw new ApiError(503, 'X', 'down', null); }} onState={(s) => { last = s; }} />);
    expect(await screen.findByText('error')).toBeInTheDocument();
    expect(last?.error?.status).toBe(503);
  });

  test('use_api_never_refetches_on_focus_or_time', async () => {
    vi.useFakeTimers();
    const load = vi.fn(async () => ({ items: [1] }));
    let last: ApiState<unknown> | undefined;
    render(<Probe load={load} onState={(s) => { last = s; }} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(load).toHaveBeenCalledTimes(1);
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
      document.dispatchEvent(new Event('visibilitychange'));
      window.dispatchEvent(new Event('online'));
      await vi.advanceTimersByTimeAsync(60 * 60_000);
    });
    expect(load).toHaveBeenCalledTimes(1);   // kills: any focus/interval refetch (a results read would clear flags)
    await act(async () => { last!.reload(); await vi.advanceTimersByTimeAsync(0); });
    expect(load).toHaveBeenCalledTimes(2);   // only an explicit reload reads again
  });

  test('a_stale_answer_never_replaces_a_newer_one', async () => {
    let resolveFirst: (v: { items: number[] }) => void = () => {};
    const first = new Promise<{ items: number[] }>((r) => { resolveFirst = r; });
    const loads = [() => first, async () => ({ items: [2] })];
    let i = 0;
    let last: ApiState<{ items: number[] }> | undefined;
    const { rerender } = render(<Probe load={() => loads[i]!()} onState={(s) => { last = s; }} dep={1} />);
    i = 1;
    rerender(<Probe load={() => loads[i]!()} onState={(s) => { last = s; }} dep={2} />);
    expect(await screen.findByText('ready')).toBeInTheDocument();
    await act(async () => { resolveFirst({ items: [1] }); });
    expect(last?.data).toEqual({ items: [2] });
  });

  test('keep_on_reload_keeps_the_data_on_screen_for_the_same_read_only', async () => {
    // Plan WEB D1: a reload of the SAME read keeps what is shown until the answer; a deps change never does.
    function Keep({ dep, load, onState }: { dep: number; load: (s: AbortSignal) => Promise<{ v: number }>;
      onState: (s: ApiState<{ v: number }>) => void }) {
      const s = useApi(load, [dep], { keepOnReload: true });
      onState(s);
      return <p>{s.state}:{s.data?.v ?? '-'}</p>;
    }
    let answer = 1;
    let release: () => void = () => undefined;
    const load = vi.fn(() => (answer === 1 ? Promise.resolve({ v: 1 })
      : new Promise<{ v: number }>((ok) => { release = () => ok({ v: answer }); })));
    let last: ApiState<{ v: number }> | undefined;
    const view = render(<Keep dep={1} load={load} onState={(s) => { last = s; }} />);
    expect(await screen.findByText('ready:1')).toBeInTheDocument();
    answer = 2;
    act(() => { last!.reload(); });
    expect(screen.getByText('ready:1')).toBeInTheDocument();         // kills: "Loading" on a reload of the same read
    await act(async () => { release(); });
    expect(await screen.findByText('ready:2')).toBeInTheDocument();
    answer = 3;
    view.rerender(<Keep dep={2} load={load} onState={(s) => { last = s; }} />);
    expect(screen.getByText('loading:-')).toBeInTheDocument();        // kills: another record's data kept while loading
    await act(async () => { release(); });
    expect(await screen.findByText('ready:3')).toBeInTheDocument();
  });

  test('a_reload_keeps_the_data_on_screen_by_default', async () => {
    // Web review r2 (Z-3, UX2-3/UX2-5): a re-read never unmounts what the person typed or was told — every read keeps
    // its data on screen while the SAME read is redone (opt out with keepOnReload: false).
    let answer = 1;
    let release: () => void = () => undefined;
    const load = () => (answer === 1 ? Promise.resolve({ items: [1] })
      : new Promise<{ items: number[] }>((ok) => { release = () => ok({ items: [answer] }); }));
    let last: ApiState<{ items: number[] }> | undefined;
    render(<Probe load={load} onState={(s) => { last = s; }} />);
    expect(await screen.findByText('ready')).toBeInTheDocument();
    answer = 2;
    act(() => { last!.reload(); });
    expect(screen.getByText('ready')).toBeInTheDocument();
    expect(last?.data).toEqual({ items: [1] });
    await act(async () => { release(); });
    await waitFor(() => expect(last?.data).toEqual({ items: [2] }));
  });

  test('without_keep_on_reload_a_reload_shows_loading', async () => {
    let answer = 1;
    let release: () => void = () => undefined;
    const load = () => (answer === 1 ? Promise.resolve({ items: [1] })
      : new Promise<{ items: number[] }>((ok) => { release = () => ok({ items: [answer] }); }));
    let last: ApiState<{ items: number[] }> | undefined;
    render(<Probe load={load} onState={(s) => { last = s; }} keep={false} />);
    expect(await screen.findByText('ready')).toBeInTheDocument();
    answer = 2;
    act(() => { last!.reload(); });
    expect(screen.getByText('loading')).toBeInTheDocument();
    await act(async () => { release(); });
  });
});
