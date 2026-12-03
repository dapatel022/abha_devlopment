import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Outlet, type RouteObject } from 'react-router';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { api } from '../api/client';
import ChooseMembership from '../pages/ChooseMembership';
import SignIn from '../pages/SignIn';
import Account from '../pages/Account';
import { DOCTOR_M, CADMIN_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json, refusal, type SignedOut } from '../test/server';
import { useApi } from '../ui/useApi';
import { RequireMembership } from './RequireMembership';
import { SessionProvider, useSession } from './SessionProvider';

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const SECOND = { ...CADMIN_M, legal_name: 'Lakeview Clinic' };

/** The test-only probe page's own answer shape (a local type: it is not the real orders list, OrderPage). */
interface ProbeAnswer { patient: string }

/** A page that reads data belonging to the membership it was opened for. */
function Probe() {
  const result = useApi((signal) => api<ProbeAnswer>('GET', '/api/v1/orders', { signal }), []);
  return (
    <section>
      <h1>Probe</h1>
      {result.data ? <p>{result.data.patient}</p> : null}
      {result.state === 'error' ? <p>failed</p> : null}
      <button type="button" onClick={result.reload}>again</button>
    </section>
  );
}

/** Switching while the page stays open (a header switcher, or a second tab's choice read on the next render). */
function Switcher() {
  const { choose } = useSession();
  return <button type="button" onClick={() => choose(SECOND.id)}>switch</button>;
}

const table: RouteObject[] = [{
  element: <SessionProvider><Outlet /></SessionProvider>,
  children: [
    { path: '/probe', element: <RequireMembership roles={['DOCTOR', 'CLINIC_ADMIN']}><Probe /></RequireMembership> },
    { path: '/stay', element: <><Switcher /><RequireMembership roles={['DOCTOR', 'CLINIC_ADMIN']}><Probe /></RequireMembership></> },
    { path: '/choose', element: <ChooseMembership /> },
    { path: '/sign-in', element: <SignIn /> },
    { path: '/account', element: <Account /> },
  ],
}];

describe('session provider', () => {
  test('switching_membership_remounts_every_page', async () => {
    // kills: keeping page state across a switch (membership A's patient left on screen while acting for B)
    const user = userEvent.setup();
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M, SECOND])),
      'GET /api/v1/orders': (c) => json(200, { patient: c.headers.get('X-Membership-Id') === DOCTOR_M.id
        ? 'Ramesh Kumar' : 'Lakshmi Iyer' } satisfies ProbeAnswer),
    });
    const { router } = renderAt('/probe', table);
    expect(await screen.findByText('Ramesh Kumar')).toBeInTheDocument();
    await router.navigate('/choose?next=%2Fprobe');
    await user.click(await screen.findByRole('button', { name: /Lakeview Clinic/ }));
    expect(await screen.findByText('Lakshmi Iyer')).toBeInTheDocument();
    expect(screen.queryByText('Ramesh Kumar')).toBeNull();
  });

  test('switching_membership_on_an_open_page_remounts_it', async () => {
    // kills: an unkeyed page keeping membership A's data after the tab starts acting for B
    const user = userEvent.setup();
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M, SECOND])),
      'GET /api/v1/orders': (c) => json(200, { patient: c.headers.get('X-Membership-Id') === DOCTOR_M.id
        ? 'Ramesh Kumar' : 'Lakshmi Iyer' } satisfies ProbeAnswer),
    });
    renderAt('/stay', table);
    expect(await screen.findByText('Ramesh Kumar')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'switch' }));
    expect(await screen.findByText('Lakshmi Iyer')).toBeInTheDocument();
    expect(screen.queryByText('Ramesh Kumar')).toBeNull();
  });

  test('clears_patient_data_on_invalid_session', async () => {
    // kills: navigating without remounting, leaving the name in the DOM
    const user = userEvent.setup();
    storeSession({ membershipId: DOCTOR_M.id });
    const server = fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'GET /api/v1/orders': () => json(200, { patient: 'Ramesh Kumar' } satisfies ProbeAnswer),
    });
    const { router } = renderAt('/probe', table);
    expect(await screen.findByText('Ramesh Kumar')).toBeInTheDocument();
    server.on('GET /api/v1/orders', () => refusal(401, 'INVALID_SESSION', 'Session missing, expired or signed out'));
    await user.click(screen.getByRole('button', { name: 'again' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/sign-in'));
    // Plan WEB C2: a session the server ended says so on the sign-in page.
    expect(router.state.location.search).toBe('?next=%2Fprobe&why=ended');
    expect(document.body.textContent).not.toContain('Ramesh Kumar');
    expect(sessionStorage.getItem('ons.session')).toBeNull();
  });

  test('membership_not_yours_403_clears_and_signs_out', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'GET /api/v1/orders': () => refusal(403, 'MEMBERSHIP_NOT_YOURS', 'You do not hold this membership'),
    });
    const { router } = renderAt('/probe', table);
    await waitFor(() => expect(router.state.location.pathname).toBe('/sign-in'));
    expect(sessionStorage.getItem('ons.session')).toBeNull();
  });

  test('membership_not_accepted_403_goes_to_account', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'GET /api/v1/orders': () => refusal(403, 'MEMBERSHIP_NOT_ACCEPTED', 'Accept this membership before using it'),
    });
    const { router } = renderAt('/probe', table);
    await waitFor(() => expect(router.state.location.pathname).toBe('/account'));
    expect(await screen.findByText(/Accept the membership before using it/)).toBeInTheDocument();
    expect(sessionStorage.getItem('ons.session')).not.toBeNull();   // still signed in
  });

  test('restored_tab_after_idle_limit_signs_out_at_app_start', async () => {
    storeSession({ membershipId: DOCTOR_M.id, lastActivityAt: Date.now() - 16 * 60_000 });
    const server = fakeServer({ 'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut) });
    const { router } = renderAt('/orders');
    await waitFor(() => expect(router.state.location.pathname).toBe('/sign-in'));
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(1);
    expect(server.called('GET /api/v1/auth/me')).toHaveLength(0);
    expect(sessionStorage.getItem('ons.session')).toBeNull();
  });

  test('back_forward_restore_signs_out_at_app_start', async () => {
    vi.spyOn(performance, 'getEntriesByType').mockReturnValue([{ type: 'back_forward' } as unknown as PerformanceEntry]);
    storeSession({ membershipId: DOCTOR_M.id });
    const server = fakeServer({ 'POST /api/v1/auth/sign-out': () => json(200, { status: 'signed_out' } satisfies SignedOut) });
    const { router } = renderAt('/orders');
    await waitFor(() => expect(router.state.location.pathname).toBe('/sign-in'));
    expect(server.called('POST /api/v1/auth/sign-out')).toHaveLength(1);
  });

  test('reload_within_the_limit_stays_signed_in_at_app_start', async () => {
    vi.spyOn(performance, 'getEntriesByType').mockReturnValue([{ type: 'reload' } as unknown as PerformanceEntry]);
    storeSession({ membershipId: DOCTOR_M.id, lastActivityAt: Date.now() - 5 * 60_000 });
    fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])) });
    renderAt('/orders');
    expect(await screen.findByRole('heading', { name: 'Orders' })).toBeInTheDocument();
  });
});
