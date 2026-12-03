import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const TOKEN = 'oni_ClaimTestToken_abcdefghijklmnop12';
// B10: the token travels only in POST bodies (backend/app/joining/router.py).
const PEEK = 'POST /api/v1/public/api-key-claims/peek';
const COLLECT = 'POST /api/v1/public/api-key-claims/collect';
const KEY = 'onk_live_SecretKeyValue_ZZZ_never_twice';

function server() {
  return fakeServer({
    [PEEK]: () => json(200, { key_name: 'ehr production', expires_at: '2026-12-05T08:35:00Z',
      destination_mask: '******0101' } satisfies Schemas['KeyClaimPeek']),
    [COLLECT]: () => json(201, { id: 'aaaaaaaa-0000-4000-8000-0000000000aa', key: KEY, key_prefix: 'onk_live_Sec',
      created_at: '2026-12-03T08:35:00Z' } satisfies Schemas['ApiKeyIssued']),
  });
}

describe('key claim', () => {
  test('claim_token_leaves_the_address_bar', async () => {
    server();
    const { router } = renderAt(`/claim-key/${TOKEN}`);
    await screen.findByText(/ehr production/);
    await waitFor(() => expect(router.state.location.pathname).toBe('/claim-key'));
  });

  test('claim_page_shows_the_key_once_with_store_it_now', async () => {
    const user = userEvent.setup();
    const s = server();
    renderAt(`/claim-key/${TOKEN}`);
    expect(s.called(COLLECT)).toHaveLength(0);   // opening the link never collects
    await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
    expect(await screen.findByText(KEY)).toBeInTheDocument();
    expect(screen.getByText(/Store it now/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Show the key/ })).toBeNull();
    expect(s.called(COLLECT)).toHaveLength(1);
    expect(s.called(COLLECT)[0]!.body).toEqual({ token: TOKEN, claim: true });
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(KEY);
    expect(sessionStorage.getItem('oni.claim')).toBeNull();
  });

  test('claim_key_leaves_memory_when_leaving', async () => {
    const user = userEvent.setup();
    server();
    const { router } = renderAt(`/claim-key/${TOKEN}`);
    await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
    await screen.findByText(KEY);
    await act(async () => { await router.navigate('/sign-in'); });
    await act(async () => { await router.navigate('/claim-key'); });
    expect(document.body.textContent).not.toContain(KEY);
    expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(KEY);
    expect(localStorage.length).toBe(0);
  });

  test('used_claim_link_says_so', async () => {
    fakeServer({ [PEEK]: () => refusal(404, 'INVITE_NOT_FOUND', 'Not valid') });
    renderAt(`/claim-key/${TOKEN}`);
    expect(await screen.findByRole('heading', { name: 'This link cannot be used' })).toBeInTheDocument();
    expect(screen.getByText(/already been used or has expired/)).toBeInTheDocument();
  });

  test('claim_page_is_axe_clean', async () => {
    const user = userEvent.setup();
    server();
    const { container } = renderAt(`/claim-key/${TOKEN}`);
    await screen.findByRole('button', { name: /Show the key/ });
    await expectNoAxeViolations(container);
    await user.click(screen.getByRole('button', { name: /Show the key/ }));
    await screen.findByText(KEY);
    await expectNoAxeViolations(container);
  });
});
