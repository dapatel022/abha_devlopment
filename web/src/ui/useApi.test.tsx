import { act, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { ApiError } from '../api/errors';
import { useApi, type ApiState } from './useApi';

function Probe<T>({ load, onState, isEmpty, dep = 1 }: { load: (s: AbortSignal) => Promise<T>;
  onState: (s: ApiState<T>) => void; isEmpty?: (d: T) => boolean; dep?: number }) {
  const s = useApi(load, [dep], isEmpty ? { isEmpty } : {});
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
});
