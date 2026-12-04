import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { CADMIN_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const LIST = 'GET /api/v1/members/me/api-keys';
const CREATE = 'POST /api/v1/members/me/api-keys';
const RAW = 'onk_live_NewKeyRawValue_shown_once_only';

function key(i: number, over: Partial<Schemas['MyKey']> = {}): Schemas['MyKey'] {
  return { id: `cccccccc-0000-4000-8000-${String(i).padStart(12, '0')}`, name: `key ${i}`, key_prefix: `onk_pref${i}`,
    created_at: '2026-12-01T08:35:00Z', last_used_at: null, revoked_at: null, ...over };
}

function setup(items: Schemas['MyKey'][], extra: Record<string, (c: never) => Response | Promise<Response>> = {}) {
  storeSession({ membershipId: CADMIN_M.id });
  let current = items;
  const server = fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([CADMIN_M])),
    [LIST]: () => json(200, { items: current } satisfies Schemas['MyKeys']),
    ...extra,
  });
  return { server, set: (next: Schemas['MyKey'][]) => { current = next; } };
}

describe('API keys', () => {
  test('new_api_key_shown_once_then_only_its_prefix', async () => {
    const user = userEvent.setup();
    const { server, set } = setup([key(1)]);
    server.on(CREATE, () => {
      set([key(1), key(2, { name: 'lis', key_prefix: 'onk_live_New' })]);
      return json(201, { id: key(2).id, key: RAW, key_prefix: 'onk_live_New',
        created_at: '2026-12-03T08:35:00Z' } satisfies Schemas['ApiKeyIssued']);
    });
    renderAt('/settings/api-keys');
    await user.type(await screen.findByLabelText(/Name of the new key/), 'lis');
    await user.click(screen.getByRole('button', { name: 'Create the key' }));
    expect(await screen.findByText(RAW)).toBeInTheDocument();
    expect(screen.getByText(/Store it now/)).toBeInTheDocument();
    expect(server.called(CREATE)[0]!.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
    expect(server.called(CREATE)[0]!.body).toEqual({ name: 'lis' });
    await user.click(screen.getByRole('button', { name: 'I have stored it' }));
    expect(screen.queryByText(RAW)).toBeNull();
    expect(await screen.findByText('onk_live_New')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain(RAW);
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(RAW);
  });

  test('a_retried_create_reuses_the_idempotency_key', async () => {
    const user = userEvent.setup();
    let first = true;
    const { server } = setup([], {
      [CREATE]: () => {
        if (first) { first = false; return Promise.reject(new TypeError('network')); }
        return json(201, { id: key(2).id, key: RAW, key_prefix: 'onk_live_New',
          created_at: '2026-12-03T08:35:00Z' } satisfies Schemas['ApiKeyIssued']);
      },
    });
    renderAt('/settings/api-keys');
    await user.type(await screen.findByLabelText(/Name of the new key/), 'lis');
    await user.click(screen.getByRole('button', { name: 'Create the key' }));
    await screen.findByText(/could not reach the service/);
    await user.click(screen.getByRole('button', { name: 'Create the key' }));
    await screen.findByText(RAW);
    const [a, b] = server.called(CREATE);
    expect(a!.headers.get('Idempotency-Key')).toBe(b!.headers.get('Idempotency-Key'));
  });

  test('key_cap_message_at_10', async () => {
    setup(Array.from({ length: 10 }, (_, i) => key(i + 1)));
    renderAt('/settings/api-keys');
    expect(await screen.findByText(/already has 10 active keys/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create the key' })).toBeDisabled();
  });

  test('a_409_too_many_keys_says_revoke_one_first', async () => {
    const user = userEvent.setup();
    setup([key(1)], { [CREATE]: () => refusal(409, 'TOO_MANY_KEYS', 'This member already holds the maximum') });
    renderAt('/settings/api-keys');
    await user.type(await screen.findByLabelText(/Name of the new key/), 'x');
    await user.click(screen.getByRole('button', { name: 'Create the key' }));
    expect(await screen.findByText(/already has 10 active keys/)).toBeInTheDocument();
  });

  test('revoking_a_key_confirms_then_deletes', async () => {
    const user = userEvent.setup();
    const { server, set } = setup([key(1)]);
    server.on(`DELETE /api/v1/members/me/api-keys/${key(1).id}`, () => {
      set([key(1, { revoked_at: '2026-12-03T09:00:00Z' })]);
      return json(200, { id: key(1).id, revoked_at: '2026-12-03T09:00:00Z' } satisfies Schemas['ApiKeyRevoked']);
    });
    renderAt('/settings/api-keys');
    await user.click(await screen.findByRole('button', { name: 'Revoke key 1' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/refused on its very next request/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Revoke the key' }));
    await waitFor(() => expect(screen.getByText('Revoked')).toBeInTheDocument());
    expect(server.called(`DELETE /api/v1/members/me/api-keys/${key(1).id}`)).toHaveLength(1);
  });

  test('api_keys_page_is_axe_clean', async () => {
    setup([key(1), key(2, { revoked_at: '2026-12-02T08:35:00Z', last_used_at: '2026-12-02T07:00:00Z' })]);
    const { container } = renderAt('/settings/api-keys');
    await screen.findByText('onk_pref2');
    await expectNoAxeViolations(container);
  });
});

describe('web review r2 (API2-28)', () => {
  test('create_is_enabled_again_after_a_revoke', async () => {
    const user = userEvent.setup();
    const { server, set } = setup([key(1), key(2)], {
      [CREATE]: () => refusal(409, 'TOO_MANY_KEYS', 'This member already has the most keys allowed'),
    });
    server.on(`DELETE /api/v1/members/me/api-keys/${key(2).id}`, () => {
      set([key(1), key(2, { revoked_at: '2026-12-04T08:00:00Z' })]);
      return json(200, key(2, { revoked_at: '2026-12-04T08:00:00Z' }));
    });
    renderAt('/settings/api-keys');
    await user.type(await screen.findByLabelText(/Name of the new key/), 'lis');
    await user.click(screen.getByRole('button', { name: 'Create the key' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create the key' })).toBeDisabled());
    await user.click(screen.getByRole('button', { name: 'Revoke key 2' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Revoke the key' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    // kills: the stale TOO_MANY_KEYS refusal keeping "Create" disabled after a key was freed
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create the key' })).toBeEnabled());
  });
});
