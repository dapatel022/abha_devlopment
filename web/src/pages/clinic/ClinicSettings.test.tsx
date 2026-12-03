import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { CADMIN_M, DOCTOR_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

function doctor(i: number, over: Partial<Schemas['DoctorOut']> = {}): Schemas['DoctorOut'] {
  return { id: `d0000000-0000-4000-8000-${String(i).padStart(12, '0')}`, full_name: `Dr. Number ${i}`, council: 'SMC-KA',
    registration_number: `KA/${i}`, hpr_id: null, has_login: false, is_active: true, verification_status: 'APPROVED',
    created_at: '2026-11-01T08:35:00Z', ...over };
}
const APP_A: Schemas['DirectoryApp'] = { id: 'a0000000-0000-4000-8000-00000000000a', legal_name: 'Care EHR', app_kind: 'EHR' };
const APP_B: Schemas['DirectoryApp'] = { id: 'a0000000-0000-4000-8000-00000000000b', legal_name: 'Family Health', app_kind: 'PHR' };
const AUTH: Schemas['AuthorisationOut'] = { id: 'au000000-0000-4000-8000-000000000001', app_member_id: APP_A.id, clinic_member_id: 'c1',
  granted_at: '2026-12-01T08:35:00Z', revoked_at: null };

function setup(over: Record<string, () => Response | Promise<Response>> = {}) {
  storeSession({ membershipId: CADMIN_M.id });
  let doctors = [doctor(1, { has_login: true }), doctor(2), doctor(3, { is_active: false })];
  const server = fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([CADMIN_M])),
    // Slices of the profile (MemberProfileOut, also the visibility answer): the settings page reads only these fields.
    'GET /api/v1/members/me': () => json(200, { kind: 'CLINIC', verification_status: 'APPROVED', suspended: false,
      reverification_fields: [], doctors_see_all_clinic_orders: false } satisfies Partial<Schemas['MemberProfileOut']>),
    'PUT /api/v1/members/me/order-visibility': () => json(200, { doctors_see_all_clinic_orders: true,
      reverification_fields: [], verification_status: 'APPROVED', suspended: false, kind: 'CLINIC' } satisfies Partial<Schemas['MemberProfileOut']>),
    'GET /api/v1/members/me/doctors': () => json(200, { items: doctors } satisfies Schemas['DoctorList']),
    'POST /api/v1/members/me/doctors': () => { doctors = [...doctors, doctor(4, { full_name: 'Dr. New One' })];
      return json(201, doctor(4)); },
    'GET /api/v1/members/me/app-authorisations': () => json(200, { items: [AUTH] } satisfies Schemas['AuthorisationList']),
    'GET /api/v1/directory/apps': () => json(200, { items: [APP_A, APP_B] } satisfies Schemas['DirectoryApps']),
    'POST /api/v1/members/me/app-authorisations': () => json(201, { ...AUTH, id: 'au2',
      app_member_id: APP_B.id } satisfies Schemas['AuthorisationOut']),
    ...over,
  });
  return server;
}

describe('clinic settings', () => {
  test('visibility_switch_is_admin_only_and_explains_seeing_is_not_acting', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/clinic/settings');
    const box = await screen.findByLabelText(/Every doctor of the clinic can see all its orders/);
    expect(box).not.toBeChecked();
    expect(screen.getByText(/Seeing is not acting/)).toBeInTheDocument();
    expect(screen.getByText(/cancel or resend only orders in their own name/)).toBeInTheDocument();
    await user.click(box);
    // Asked first, naming the effect (web review r1, Y-4 / UX-34).
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, change it' }));
    await waitFor(() => expect(server.called('PUT /api/v1/members/me/order-visibility')).toHaveLength(1));
    expect(server.called('PUT /api/v1/members/me/order-visibility')[0]!.body)
      .toEqual({ doctors_see_all_clinic_orders: true });
    await waitFor(() => expect(box).toBeChecked());
  });

  test('a_doctor_cannot_open_clinic_settings', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])) });
    renderAt('/clinic/settings');
    expect(await screen.findByRole('heading', { name: 'This page is not for your role' })).toBeInTheDocument();
  });

  test('add_doctor_needs_council_and_registration', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/clinic/settings');
    await user.type(await screen.findByLabelText(/New doctor's full name/), 'Dr. New One');
    await user.click(screen.getByRole('button', { name: 'Add the doctor' }));
    expect(await screen.findByText("Choose the doctor's medical council.")).toBeInTheDocument();
    expect(server.called('POST /api/v1/members/me/doctors')).toHaveLength(0);
    await user.selectOptions(screen.getByLabelText(/New doctor's medical council/), 'NMC');
    await user.type(screen.getByLabelText(/New doctor's registration number/), 'NMC/444');
    await user.click(screen.getByRole('button', { name: 'Add the doctor' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/doctors')).toHaveLength(1));
    const call = server.called('POST /api/v1/members/me/doctors')[0]!;
    expect(call.body).toEqual({ full_name: 'Dr. New One', council: 'NMC', registration_number: 'NMC/444' });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
    expect(await screen.findByText('Dr. New One')).toBeInTheDocument();
  });

  test('link_me_refusal_shows_the_servers_reason', async () => {
    const user = userEvent.setup();
    setup({ [`POST /api/v1/members/me/doctors/${doctor(2).id}/link-me`]: () => refusal(409, 'DOCTOR_PREVIOUSLY_LINKED',
      'This doctor has had a login before; send a DOCTOR invite to that phone instead') });
    renderAt('/clinic/settings');
    await user.click(await screen.findByRole('button', { name: 'I am Dr. Number 2' }));
    expect(await screen.findByText(/has had a login before; send a DOCTOR invite/)).toBeInTheDocument();
  });

  test('deactivate_and_reactivate_confirm', async () => {
    const user = userEvent.setup();
    const off = `POST /api/v1/members/me/doctors/${doctor(2).id}/deactivate`;
    const on = `POST /api/v1/members/me/doctors/${doctor(3).id}/reactivate`;
    const server = setup({ [off]: () => json(200, doctor(2, { is_active: false })),
      [on]: () => json(200, doctor(3)) });
    renderAt('/clinic/settings');
    await user.click(await screen.findByRole('button', { name: 'Deactivate Dr. Number 2' }));
    let dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/No new order can name this doctor/)).toBeInTheDocument();
    expect(server.called(off)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Deactivate' }));
    await waitFor(() => expect(server.called(off)).toHaveLength(1));
    await user.click(screen.getByRole('button', { name: 'Reactivate Dr. Number 3' }));
    dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Reactivate' }));
    await waitFor(() => expect(server.called(on)).toHaveLength(1));
  });

  test('authorise_an_app_from_the_directory_and_revoke_with_confirm', async () => {
    const user = userEvent.setup();
    const revoke = `POST /api/v1/members/me/app-authorisations/${AUTH.id}/revoke`;
    const server = setup({ [revoke]: () => json(200, { ...AUTH,
      revoked_at: '2026-12-03T09:00:00Z' } satisfies Schemas['AuthorisationOut']) });
    renderAt('/clinic/settings');
    expect(await screen.findByText('Care EHR')).toBeInTheDocument();
    const select = screen.getByLabelText(/Software to authorise/);
    expect([...select.querySelectorAll('option')].map((o) => o.textContent)).not.toContain('Care EHR');
    await user.selectOptions(select, APP_B.id);
    await user.click(screen.getByRole('button', { name: 'Authorise' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/app-authorisations')).toHaveLength(1));
    const call = server.called('POST /api/v1/members/me/app-authorisations')[0]!;
    expect(call.body).toEqual({ app_member_id: APP_B.id });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
    await user.click(screen.getByRole('button', { name: 'Withdraw the authorisation of Care EHR' }));
    const dialog = await screen.findByRole('dialog');
    expect(server.called(revoke)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Withdraw' }));
    await waitFor(() => expect(server.called(revoke)).toHaveLength(1));
  });

  test('clinic_settings_is_axe_clean', async () => {
    setup();
    const { container } = renderAt('/clinic/settings');
    await screen.findByText('Care EHR');
    await screen.findByText('Dr. Number 3');
    await expectNoAxeViolations(container);
  });
});

describe('clinic settings — a failed switch', () => {
  test('a_refused_visibility_change_is_undone_and_said', async () => {
    const user = userEvent.setup();
    setup({ 'PUT /api/v1/members/me/order-visibility': () => refusal(403, 'ROLE_NOT_ALLOWED', 'Only a clinic admin') });
    renderAt('/clinic/settings');
    const box = await screen.findByLabelText(/Every doctor of the clinic can see all its orders/);
    await user.click(box);
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, change it' }));
    expect(await within(screen.getByRole('dialog')).findByText('Only a clinic admin')).toBeInTheDocument();
    expect(box).not.toBeChecked();
  });
});
