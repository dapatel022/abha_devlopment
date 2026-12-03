/** Web review round 1 — the key-claim and invite links (Y-14 / SEC-4). */
import { act, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { renderAt } from '../../test/render';
import { fakeServer, json } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); vi.restoreAllMocks(); });
// The public chunk is loaded once with REAL timers (its lazy import does not finish under fake time).
beforeAll(async () => { await import('../../areas/public/PublicArea'); }, 120_000);

const TOKEN = 'oni_ClaimTestToken_abcdefghijklmnop12';
const KEY = 'onk_live_SecretKeyValue_ZZZ_never_twice';

function server() {
  return fakeServer({
    ['POST /api/v1/public/api-key-claims/peek']: () => json(200, { key_name: 'ehr production',
      expires_at: '2026-12-05T08:35:00Z', destination_mask: '******0101' } satisfies Schemas['KeyClaimPeek']),
    ['POST /api/v1/public/api-key-claims/collect']: () => json(201, { id: 'aaaaaaaa-0000-4000-8000-0000000000aa', key: KEY,
      key_prefix: 'onk_live_Sec', created_at: '2026-12-03T08:35:00Z' } satisfies Schemas['ApiKeyIssued']),
    ['POST /api/v1/public/invites/peek']: () => json(200, { purpose: 'CONTACT_CHANGE', member_kind: 'LAB',
      legal_name: 'Hill Diagnostics', destination_mask: '******0101', expires_at: '2026-12-05T08:35:00Z', role: null } satisfies Schemas['InvitePeek']),
  });
}

describe('a collected key on a public page', () => {
  test('claimed_key_has_a_stored_it_button_that_drops_it', async () => {
    const user = userEvent.setup();
    server();
    renderAt(`/claim-key/${TOKEN}`);
    await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
    expect(await screen.findByText(KEY)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'I have stored it' }));
    expect(screen.queryByText(KEY)).toBeNull();
  });

  test('claimed_key_disappears_after_10_minutes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    server();
    renderAt(`/claim-key/${TOKEN}`);
    await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
    expect(await screen.findByText(KEY)).toBeInTheDocument();
    await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60_000 + 1000); });
    // kills: no time limit (the key left on an unattended shared screen).
    expect(screen.queryByText(KEY)).toBeNull();
  });
});

describe('the restore rule for invite and claim links', () => {
  test.each([['oni.claim', '/claim-key'], ['oni.invite', '/join']])(
    'restored_%s_after_the_limit_forgets_the_token', async (key, path) => {
      const s = server();
      sessionStorage.setItem(key, JSON.stringify({ token: TOKEN, lastActivityAt: Date.now() - 16 * 60_000 }));
      renderAt(path);
      expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
      expect(sessionStorage.getItem(key)).toBeNull();
      expect(s.calls.filter((c) => c.url.includes(TOKEN) || JSON.stringify(c.body ?? '').includes(TOKEN))).toHaveLength(0);
    });

  test.each([['oni.claim', '/claim-key'], ['oni.invite', '/join']])(
    'a_back_forward_restore_of_%s_forgets_the_token', async (key, path) => {
      vi.spyOn(performance, 'getEntriesByType').mockReturnValue([{ type: 'back_forward' } as unknown as PerformanceEntry]);
      const s = server();
      sessionStorage.setItem(key, JSON.stringify({ token: TOKEN, lastActivityAt: Date.now() }));
      renderAt(path);
      expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
      expect(sessionStorage.getItem(key)).toBeNull();
      // Forgotten BEFORE any request: the token never left the tab.
      expect(s.calls.filter((c) => c.url.includes(TOKEN) || JSON.stringify(c.body ?? '').includes(TOKEN))).toHaveLength(0);
    });

  test('a_fresh_stored_link_still_works_after_a_reload', async () => {
    server();
    sessionStorage.setItem('oni.claim', JSON.stringify({ token: TOKEN, lastActivityAt: Date.now() - 60_000 }));
    renderAt('/claim-key');
    expect(await screen.findByText(/ehr production/)).toBeInTheDocument();
  });

  test('the_token_is_stored_with_its_time', async () => {
    server();
    renderAt(`/claim-key/${TOKEN}`);
    await screen.findByText(/ehr production/);
    const stored = JSON.parse(sessionStorage.getItem('oni.claim') ?? '{}') as { token?: string; lastActivityAt?: number };
    expect(stored.token).toBe(TOKEN);
    expect(typeof stored.lastActivityAt).toBe('number');
  });
});
