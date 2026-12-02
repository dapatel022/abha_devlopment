import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, test, vi } from 'vitest';
import { ApiError } from '../api/errors';
import { expectNoAxeViolations } from '../test/axe';
import { StateView } from './StateView';
import type { ApiState } from './useApi';

const err = (status: number, message = 'The server said no') => new ApiError(status, 'X', message, null);
function state<T>(s: Partial<ApiState<T>>): ApiState<T> {
  return { state: 'loading', reload: vi.fn(), ...s };
}

describe('StateView', () => {
  test('loading_is_announced', () => {
    render(<StateView result={state({})}>{() => <p>data</p>}</StateView>);
    expect(screen.getByRole('status')).toHaveTextContent('Loading');
  });

  test('ready_renders_the_data', () => {
    render(<StateView result={state({ state: 'ready', data: { n: 3 } })}>{(d) => <p>n = {d.n}</p>}</StateView>);
    expect(screen.getByText('n = 3')).toBeInTheDocument();
  });

  test('empty_shows_its_text', () => {
    render(<StateView result={state({ state: 'empty', data: [] })} empty="No orders yet.">{() => <p>data</p>}</StateView>);
    expect(screen.getByText('No orders yet.')).toBeInTheDocument();
    expect(screen.queryByText('data')).toBeNull();
  });

  test('state_view_offers_retry_only_for_network_and_server', async () => {
    const user = userEvent.setup();
    for (const [status, retry] of [[0, true], [503, true], [500, true], [403, false], [404, false], [422, false],
      [409, false], [401, false]] as const) {
      const reload = vi.fn();
      const { unmount } = render(
        <StateView result={state({ state: 'error', error: err(status), reload })}>{() => <p>data</p>}</StateView>);
      const button = screen.queryByRole('button', { name: 'Try again' });
      expect(Boolean(button)).toBe(retry);
      if (button) { await user.click(button); expect(reload).toHaveBeenCalledTimes(1); }
      expect(screen.getByRole('alert')).toBeInTheDocument();
      unmount();
    }
  });

  test('network_errors_use_our_words_and_refusals_the_servers', () => {
    const { unmount } = render(<StateView result={state({ state: 'error', error: new ApiError(0, 'NETWORK_ERROR', 'x', null) })}>{() => null}</StateView>);
    expect(screen.getByRole('alert')).toHaveTextContent('We could not reach the service');
    unmount();
    render(<StateView result={state({ state: 'error', error: err(403, 'Only clinic admins can see this') })}>{() => null}</StateView>);
    expect(screen.getByRole('alert')).toHaveTextContent('Only clinic admins can see this');
  });

  test('a_page_may_word_a_kind_itself', () => {
    render(<StateView result={state({ state: 'error', error: err(404) })}
      errorText={{ not_found: 'This order is no longer at your lab.' }}>{() => null}</StateView>);
    expect(screen.getByRole('alert')).toHaveTextContent('This order is no longer at your lab.');
  });

  test('axe_clean', async () => {
    const { container } = render(
      <StateView result={state({ state: 'error', error: err(503) })}>{() => null}</StateView>);
    await expectNoAxeViolations(container);
  });
});
