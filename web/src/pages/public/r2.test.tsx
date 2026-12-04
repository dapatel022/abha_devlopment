/** Web review round 2 — the public link pages: SEC2-3 / Z-14 (back/forward cache), API2-22 / Z-15 (a lost key-claim
 *  answer), Z-4 (Enter never sends a join form). */
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); sessionStorage.clear(); });

const CLAIM_TOKEN = 'oni_ClaimTestToken_abcdefghijklmnop12';
const JOIN_TOKEN = 'oni_JoinTestToken_abcdefghijklmnop123';
const PEEK = 'POST /api/v1/public/api-key-claims/peek';
const COLLECT = 'POST /api/v1/public/api-key-claims/collect';
const INVITE_PEEK = 'POST /api/v1/public/invites/peek';
const INVITE_DONE = 'POST /api/v1/public/invites/complete';
const KEY = 'onk_live_SecretKeyValue_ZZZ_never_twice';

const claimPeek = () => json(200, { key_name: 'ehr production', expires_at: '2026-12-05T08:35:00Z',
  destination_mask: '******0101' } satisfies Schemas['KeyClaimPeek']);
const issued = () => json(201, { id: 'aaaaaaaa-0000-4000-8000-0000000000aa', key: KEY, key_prefix: 'onk_live_Sec',
  created_at: '2026-12-03T08:35:00Z' } satisfies Schemas['ApiKeyIssued']);
const invitePeek = () => json(200, { purpose: 'MEMBER_JOIN', member_kind: 'CLINIC', legal_name: 'Sunrise Clinic',
  destination_mask: '******0101', expires_at: '2026-12-05T08:35:00Z', role: null } satisfies Schemas['InvitePeek']);

function pageTransition(type: 'pagehide' | 'pageshow', persisted: boolean) {
  const e = new Event(type) as Event & { persisted: boolean };
  Object.defineProperty(e, 'persisted', { value: persisted });
  act(() => { window.dispatchEvent(e); });
}

describe('SEC2-3: a shown key or a held token never comes back with Back', () => {
  test('claimed_key_is_dropped_on_pagehide_and_not_shown_after_a_bfcache_restore', async () => {
    const user = userEvent.setup();
    fakeServer({ [PEEK]: claimPeek, [COLLECT]: issued });
    renderAt(`/claim-key#${CLAIM_TOKEN}`);
    await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
    expect(await screen.findByText(KEY)).toBeInTheDocument();
    pageTransition('pagehide', true);
    pageTransition('pageshow', true);
    expect(document.body.textContent).not.toContain(KEY);
    expect(document.querySelector('.secret')).toBeNull();
    expect(screen.getByText(/The key is no longer shown on this page/)).toBeInTheDocument();
  });

  test('claim_token_is_forgotten_after_a_bfcache_restore_before_the_key_was_shown', async () => {
    fakeServer({ [PEEK]: claimPeek, [COLLECT]: issued });
    renderAt(`/claim-key#${CLAIM_TOKEN}`);
    expect(await screen.findByRole('button', { name: 'Show the key now (only once)' })).toBeInTheDocument();
    pageTransition('pagehide', true);
    expect(sessionStorage.getItem('oni.claim')).toBeNull();
    pageTransition('pageshow', true);
    expect(screen.queryByRole('button', { name: 'Show the key now (only once)' })).toBeNull();
    // AA-6: the restored page is shown again after two frames (the curtain) — read it once it is visible.
    expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
  });

  test('join_token_is_forgotten_on_pagehide_and_the_form_closed_after_a_bfcache_restore', async () => {
    fakeServer({ [INVITE_PEEK]: invitePeek });
    renderAt(`/join#${JOIN_TOKEN}`);
    expect(await screen.findByLabelText(/Address line 1/)).toBeInTheDocument();
    pageTransition('pagehide', true);
    expect(sessionStorage.getItem('oni.invite')).toBeNull();
    pageTransition('pageshow', true);
    expect(screen.queryByLabelText(/Address line 1/)).toBeNull();
    // AA-6: the restored page is shown again after two frames (the curtain) — read it once it is visible.
    expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
  });

  test('a_plain_reload_keeps_the_join_token', async () => {
    // pagehide WITHOUT persisted is a reload or a close: the tab's own store keeps the link for the reload (W-2 rules).
    fakeServer({ [INVITE_PEEK]: invitePeek });
    renderAt(`/join#${JOIN_TOKEN}`);
    await screen.findByLabelText(/Address line 1/);
    pageTransition('pagehide', false);
    expect(JSON.parse(sessionStorage.getItem('oni.invite') ?? '{}').token).toBe(JOIN_TOKEN);
  });
});

describe('API2-22: a key claim whose answer was lost', () => {
  test('lost_claim_answer_retries_the_same_claim_then_says_ask_for_a_new_link', async () => {
    const user = userEvent.setup();
    let calls = 0;
    const s = fakeServer({
      [PEEK]: claimPeek,
      // The first answer is lost after the server made the key; the claim is used up, so the retry is refused 404.
      [COLLECT]: () => { calls += 1; return calls === 1 ? Promise.reject(new TypeError('network'))
        : refusal(404, 'INVITE_NOT_FOUND', 'Not found'); },
    });
    renderAt(`/claim-key#${CLAIM_TOKEN}`);
    await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
    expect(await screen.findByText(/We could not confirm whether the key was made/)).toBeInTheDocument();
    // The same claim is tried again (same token, same body) — never a dead page after a lost answer.
    await user.click(screen.getByRole('button', { name: 'Show the key now (only once)' }));
    await waitFor(() => expect(s.called(COLLECT)).toHaveLength(2));
    expect(s.called(COLLECT).map((c) => c.body)).toEqual([{ token: CLAIM_TOKEN, claim: true }, { token: CLAIM_TOKEN, claim: true }]);
    const said = await screen.findByRole('alert');
    expect(said).toHaveTextContent('The key may have been made when the connection dropped, but it can be shown only once.');
    expect(said).toHaveTextContent('Ask the network team for a new key-claim link, and to revoke the key you never saw.');
    expect(document.body.textContent).not.toContain('already been used or has expired');
  });

  test('a_retry_that_gets_the_key_shows_it', async () => {
    const user = userEvent.setup();
    let calls = 0;
    fakeServer({ [PEEK]: claimPeek,
      [COLLECT]: () => { calls += 1; return calls === 1 ? Promise.reject(new TypeError('network')) : issued(); } });
    renderAt(`/claim-key#${CLAIM_TOKEN}`);
    await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
    await screen.findByText(/We could not confirm whether the key was made/);
    await user.click(screen.getByRole('button', { name: 'Show the key now (only once)' }));
    expect(await screen.findByText(KEY)).toBeInTheDocument();
  });
});

describe('Z-4: Enter never sends a join form', () => {
  test('enter_in_a_join_field_never_sends', async () => {
    const user = userEvent.setup();
    const s = fakeServer({ [INVITE_PEEK]: invitePeek, [INVITE_DONE]: () => json(200, { purpose: 'MEMBER_JOIN',
      member_id: 'aaaaaaaa-0000-4000-8000-000000000001', channel_confirmed: true, next_step: 'SIGN_IN' } satisfies Schemas['InviteCompleted']) });
    renderAt(`/join#${JOIN_TOKEN}`);
    await user.type(await screen.findByLabelText(/Address line 1/), '9 Test Lane{Enter}');
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(s.called(INVITE_DONE)).toHaveLength(0);
    // The form's own checks did not run either (nothing was "sent" and refused): no field errors appear.
    expect(screen.queryByText(/Enter the doctor's/)).toBeNull();
  });
});
