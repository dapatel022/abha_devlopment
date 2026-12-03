/** Plan WEB B10 web half (review r1 SEC-2): invite and key-claim tokens arrive in the URL FRAGMENT (`/join#oni_…`,
 *  `/claim-key#oni_…`) or — for links already texted — in the old path form (`/join/oni_…`); either way they leave the
 *  address at once (in the ENTRY chunk, like `/o#…`) and travel to the API ONLY in POST bodies
 *  (backend/app/joining/router.py: `POST /public/invites/peek|complete`, `POST /public/api-key-claims/peek|collect`). */
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { bootScrub } from '../../boot';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Seen } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });

const TOKEN = 'oni_FragmentToken_abcdefghijklmnopqrstu';
const KEY = 'onk_live_SecretKeyValue_ZZZ_never_twice';
const INVITE_PEEK = 'POST /api/v1/public/invites/peek';
const INVITE_COMPLETE = 'POST /api/v1/public/invites/complete';
const CLAIM_PEEK = 'POST /api/v1/public/api-key-claims/peek';
const CLAIM_COLLECT = 'POST /api/v1/public/api-key-claims/collect';

function staffPeek(): Schemas['InvitePeek'] {
  return { purpose: 'STAFF_JOIN', member_kind: 'CLINIC', legal_name: 'Sunrise Clinic', destination_mask: '******0101',
    expires_at: '2026-12-05T08:35:00Z', role: 'CLINIC_STAFF' };
}

function servers() {
  return fakeServer({
    [INVITE_PEEK]: () => json(200, staffPeek()),
    [INVITE_COMPLETE]: () => json(200, { purpose: 'STAFF_JOIN', member_id: 'aaaaaaaa-0000-4000-8000-000000000001',
      channel_confirmed: true, next_step: 'SIGN_IN' } satisfies Schemas['InviteCompleted']),
    [CLAIM_PEEK]: () => json(200, { key_name: 'ehr production', expires_at: '2026-12-05T08:35:00Z',
      destination_mask: '******0101' } satisfies Schemas['KeyClaimPeek']),
    [CLAIM_COLLECT]: () => json(201, { id: 'aaaaaaaa-0000-4000-8000-0000000000aa', key: KEY, key_prefix: 'onk_live_Sec',
      created_at: '2026-12-03T08:35:00Z' } satisfies Schemas['ApiKeyIssued']),
  });
}

/** The token may be in a POST body; never in a request's path or query, never in a header. */
function tokenOutsideBodies(calls: Seen[]): string[] {
  return calls.filter((c) => c.url.includes(TOKEN) || [...c.headers.values()].some((v) => v.includes(TOKEN)))
    .map((c) => `${c.method} ${c.url}`);
}

describe('the entry chunk takes the token out of the address (before any page chunk loads)', () => {
  test.each([['/join', 'oni.invite'], ['/claim-key', 'oni.claim']])(
    'a_fragment_token_on_%s_is_scrubbed_and_kept_in_this_tab', (path, key) => {
      window.history.replaceState(null, '', `${path}#${TOKEN}`);
      bootScrub();
      expect(window.location.pathname).toBe(path);
      expect(window.location.hash).toBe('');
      expect(window.location.href).not.toContain(TOKEN);
      expect(JSON.parse(sessionStorage.getItem(key) ?? '{}').token).toBe(TOKEN);
    });

  test.each([['/join', 'oni.invite'], ['/claim-key', 'oni.claim']])(
    'the_old_path_form_on_%s_is_scrubbed_too', (path, key) => {
      // Links texted before the move (backend `joining/service.py` still texts `/join/<token>`, `/claim-key/<token>`).
      window.history.replaceState(null, '', `${path}/${TOKEN}`);
      bootScrub();
      expect(window.location.pathname).toBe(path);
      expect(window.location.href).not.toContain(TOKEN);
      expect(JSON.parse(sessionStorage.getItem(key) ?? '{}').token).toBe(TOKEN);
    });

  test('a_malformed_fragment_leaves_the_address_and_nothing_is_kept', () => {
    sessionStorage.setItem('oni.invite', JSON.stringify({ token: TOKEN, lastActivityAt: Date.now() }));
    window.history.replaceState(null, '', '/join#not-a-token');
    bootScrub();
    expect(window.location.hash).toBe('');
    // A new (even broken) link replaces an older one in this tab: the page then says the link cannot be used.
    expect(sessionStorage.getItem('oni.invite')).toBeNull();
  });

  test('other_addresses_are_left_alone', () => {
    window.history.replaceState(null, '', '/joining#section');
    bootScrub();
    expect(window.location.hash).toBe('#section');
    expect(sessionStorage.getItem('oni.invite')).toBeNull();
  });
});

describe('the token travels only in POST bodies', () => {
  test('peek_sends_the_token_in_the_body', async () => {
    const s = servers();
    const { router } = renderAt(`/join#${TOKEN}`);
    expect(await screen.findByText(/You are invited to join Sunrise Clinic/)).toBeInTheDocument();
    expect(s.called(INVITE_PEEK)[0]!.body).toEqual({ token: TOKEN });
    await waitFor(() => expect(router.state.location.hash).toBe(''));
    expect(router.state.location.pathname).toBe('/join');
    expect(tokenOutsideBodies(s.calls)).toEqual([]);
  });

  test('complete_sends_the_token_and_the_form_in_the_body', async () => {
    const user = userEvent.setup();
    const s = servers();
    renderAt(`/join#${TOKEN}`);
    await user.click(await screen.findByRole('button', { name: /Accept/ }));
    await screen.findByRole('link', { name: 'Sign in' });
    expect(s.called(INVITE_COMPLETE)[0]!.body).toEqual({ token: TOKEN, data: { accept: true } });
    expect(tokenOutsideBodies(s.calls)).toEqual([]);
    // Used up: forgotten in this tab.
    expect(sessionStorage.getItem('oni.invite')).toBeNull();
  });

  test('an_old_path_link_is_also_peeked_by_post', async () => {
    const s = servers();
    const { router } = renderAt(`/join/${TOKEN}`);
    expect(await screen.findByText(/You are invited to join Sunrise Clinic/)).toBeInTheDocument();
    await waitFor(() => expect(router.state.location.pathname).toBe('/join'));
    expect(s.called(INVITE_PEEK)).toHaveLength(1);
    expect(tokenOutsideBodies(s.calls)).toEqual([]);
  });

  test('claim_peek_and_collect_send_the_token_in_the_body', async () => {
    const user = userEvent.setup();
    const s = servers();
    renderAt(`/claim-key#${TOKEN}`);
    await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
    expect(await screen.findByText(KEY)).toBeInTheDocument();
    expect(s.called(CLAIM_PEEK)[0]!.body).toEqual({ token: TOKEN });
    expect(s.called(CLAIM_COLLECT)[0]!.body).toEqual({ token: TOKEN, claim: true });
    expect(tokenOutsideBodies(s.calls)).toEqual([]);
    expect(sessionStorage.getItem('oni.claim')).toBeNull();
  });

  test('an_old_path_claim_link_is_also_peeked_by_post', async () => {
    const s = servers();
    renderAt(`/claim-key/${TOKEN}`);
    expect(await screen.findByText(/ehr production/)).toBeInTheDocument();
    expect(s.called(CLAIM_PEEK)[0]!.body).toEqual({ token: TOKEN });
    expect(tokenOutsideBodies(s.calls)).toEqual([]);
  });

  test('a_dead_link_from_the_body_peek_says_so_and_forgets_the_token', async () => {
    const s = fakeServer({ [INVITE_PEEK]: () => refusal(404, 'INVITE_NOT_FOUND', 'This link cannot be used.') });
    renderAt(`/join#${TOKEN}`);
    expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
    expect(sessionStorage.getItem('oni.invite')).toBeNull();
    expect(tokenOutsideBodies(s.calls)).toEqual([]);
  });
});
