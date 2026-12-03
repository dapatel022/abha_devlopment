import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { expectNoAxeViolations } from '../test/axe';
import type { Schemas } from '../api/types';
import { CADMIN_M, DOCTOR_M, LADMIN_M, LSTAFF_M, OPERATOR_M, STAFF_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json } from '../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

async function navLabels(m: Schemas['MembershipOut'], path: string) {
  storeSession({ membershipId: m.id });
  fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([m])) });
  const utils = renderAt(path);
  const nav = await screen.findByRole('navigation', { name: 'Main menu' });
  const labels = within(nav).getAllByRole('link').map((a) => a.textContent);
  utils.unmount();
  return labels;
}

describe('shell and roles', () => {
  test('nav_shows_only_the_roles_pages', async () => {
    // kills: the old DOCTOR nav without New order and Shortlist (W-9)
    expect(await navLabels(DOCTOR_M, '/orders')).toEqual(['Orders', 'New order', 'Shortlist']);
    expect(await navLabels(STAFF_M, '/orders')).toEqual(['Orders', 'New order']);
    // A clinic admin may be a self-linked doctor with a shortlist (web review r1, API-11).
    expect(await navLabels(CADMIN_M, '/orders')).toEqual(['Orders', 'New order', 'Shortlist', 'Settings', 'API keys',
      'Webhooks', 'People']);
    expect(await navLabels(LSTAFF_M, '/lab/orders')).toEqual(['Lab orders', 'Counter']);
    expect(await navLabels(LADMIN_M, '/lab/orders')).toEqual(['Lab orders', 'Counter', 'Tests and prices', 'Profile',
      'ABHA', 'Billing', 'API keys', 'Webhooks', 'People']);
    expect(await navLabels(OPERATOR_M, '/operator/review')).toEqual(['Review queue', 'Members', 'Catalogue',
      'Critical alerts', 'Texts', 'ABDM', 'Billing', 'DHIS']);
  });

  test('direct_url_to_another_roles_page_is_refused_by_require_membership', async () => {
    for (const [m, path] of [[LSTAFF_M, '/orders'], [STAFF_M, '/clinic/shortlist'], [DOCTOR_M, '/settings/api-keys'],
      [CADMIN_M, '/operator/members'], [OPERATOR_M, '/lab/orders'], [LSTAFF_M, '/lab/billing']] as const) {
      storeSession({ membershipId: m.id });
      fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([m])) });
      const utils = renderAt(path);
      expect(await screen.findByRole('heading', { name: 'This page is not for your role' })).toBeInTheDocument();
      utils.unmount();
    }
  });

  test('home_sends_each_role_to_its_start_page', async () => {
    for (const [m, home] of [[DOCTOR_M, '/orders'], [LADMIN_M, '/lab/orders'], [OPERATOR_M, '/operator/review']] as const) {
      storeSession({ membershipId: m.id });
      fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([m])) });
      const utils = renderAt('/');
      await screen.findByRole('navigation', { name: 'Main menu' });
      expect(utils.router.state.location.pathname).toBe(home);
      utils.unmount();
    }
  });

  test('skip_link_and_landmarks_present', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])) });
    const { container } = renderAt('/orders');
    await screen.findByRole('heading', { name: 'Orders' });
    const skip = screen.getByRole('link', { name: 'Skip to main content' });
    expect(skip).toHaveAttribute('href', '#main');
    expect(container.querySelector('main#main')).not.toBeNull();
    expect(screen.getByRole('banner')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Main menu' })).toBeInTheDocument();
    expect(screen.getByRole('main')).toBeInTheDocument();
    expect(screen.getByRole('banner')).toHaveTextContent('Sunrise Clinic');
    expect(screen.getByRole('banner')).toHaveTextContent('Doctor');
    await expectNoAxeViolations(container);
  });

  test('several_memberships_without_a_choice_go_to_choose', async () => {
    storeSession({ membershipId: null });
    fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M, LSTAFF_M])) });
    const { router } = renderAt('/orders');
    expect(await screen.findByRole('heading', { name: 'Choose where you are working' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/choose');
    expect(router.state.location.search).toBe('?next=%2Forders');
  });

  test('a_token_in_an_invite_address_is_removed_at_once', async () => {
    // Since A8 the page moves the token to sessionStorage and replaces the address through the router (a real
    // browser's history.replaceState; proved in e2e/join.spec.ts) — the memory router's location is the address here.
    fakeServer({});
    const { router } = renderAt('/join/oni_secret_token_x');
    await screen.findByRole('heading', { name: 'Join the network' });
    await waitFor(() => expect(router.state.location.pathname).toBe('/join'));
  });
});
