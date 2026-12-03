import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { CADMIN_M, LADMIN_M, USER, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, type MembershipRevoked, type StaffInviteRevoked } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const PEOPLE: Schemas['MemberPersonOut'][] = [
  { id: 'a0000000-0000-4000-8000-000000000001', user_id: USER.id, full_name: USER.full_name, phone_mask: '******0101',
    role: 'CLINIC_ADMIN', created_at: '2026-11-01T08:35:00Z' },
  { id: 'a0000000-0000-4000-8000-000000000002', user_id: 'b0000000-0000-4000-8000-000000000002', full_name: 'Meena Desk',
    phone_mask: '******0202', role: 'CLINIC_STAFF', created_at: '2026-11-02T08:35:00Z' },
];
const INVITES: Schemas['PendingStaffInvite'][] = [{ id: 'c0000000-0000-4000-8000-000000000001', role: 'CLINIC_STAFF', invitee_name: 'Ravi New',
  destination_mask: '******0303', expires_at: '2026-12-05T08:35:00Z', created_at: '2026-12-03T08:35:00Z' }];
const DOCTORS: Schemas['DoctorOut'][] = [
  { id: 'd0000000-0000-4000-8000-000000000001', full_name: 'Dr. Linked', council: 'NMC', registration_number: 'N/1',
    hpr_id: null, has_login: true, is_active: true, verification_status: 'APPROVED', created_at: '2026-11-01T08:35:00Z' },
  { id: 'd0000000-0000-4000-8000-000000000002', full_name: 'Dr. Unlinked', council: 'NMC', registration_number: 'N/2',
    hpr_id: null, has_login: false, is_active: true, verification_status: 'APPROVED', created_at: '2026-11-01T08:35:00Z' },
];

function setup(m = CADMIN_M) {
  storeSession({ membershipId: m.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([m])),
    'GET /api/v1/members/me/memberships': () => json(200, { items: PEOPLE } satisfies Schemas['MemberPeople']),
    'GET /api/v1/members/me/staff-invites': () => json(200, { items: INVITES } satisfies Schemas['PendingStaffInvites']),
    'GET /api/v1/members/me/doctors': () => json(200, { items: DOCTORS } satisfies Schemas['DoctorList']),
    'POST /api/v1/members/me/staff-invites': () => json(201, { invite_id: 'c0000000-0000-4000-8000-000000000009',
      role: 'DOCTOR', expires_at: '2026-12-05T08:35:00Z', destination_mask: '******0404' } satisfies Schemas['StaffInviteIssued']),
  });
}

describe('people', () => {
  test('people_list_shows_masks_and_revoke', async () => {
    const user = userEvent.setup();
    const server = setup();
    server.on(`POST /api/v1/members/me/memberships/${PEOPLE[1]!.id}/revoke`, () => json(200, { id: PEOPLE[1]!.id,
      revoked_at: '2026-12-03T09:00:00Z' } satisfies MembershipRevoked));
    renderAt('/settings/people');
    expect(await screen.findByText('******0202')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: `Remove ${USER.full_name}` })).toBeNull();   // not yourself
    await user.click(screen.getByRole('button', { name: 'Remove Meena Desk' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Remove access' }));
    await waitFor(() => expect(server.called(`POST /api/v1/members/me/memberships/${PEOPLE[1]!.id}/revoke`))
      .toHaveLength(1));
  });

  test('staff_invite_roles_by_member_kind', async () => {
    setup(CADMIN_M);
    const { unmount } = renderAt('/settings/people');
    const role = await screen.findByLabelText(/^Role/);
    expect([...role.querySelectorAll('option')].map((o) => o.value).filter(Boolean))
      .toEqual(['DOCTOR', 'CLINIC_STAFF', 'CLINIC_ADMIN']);
    unmount();
    vi.unstubAllGlobals();
    sessionStorage.clear();
    setup(LADMIN_M);
    renderAt('/settings/people');
    const labRole = await screen.findByLabelText(/^Role/);
    expect([...labRole.querySelectorAll('option')].map((o) => o.value).filter(Boolean))
      .toEqual(['LAB_STAFF', 'LAB_ADMIN']);
  });

  test('doctor_invite_names_a_doctor_record_without_a_login', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/settings/people');
    await user.selectOptions(await screen.findByLabelText(/^Role/), 'DOCTOR');
    const doctor = await screen.findByLabelText(/Which doctor/);
    expect([...doctor.querySelectorAll('option')].map((o) => o.textContent)).not.toContain('Dr. Linked');
    await user.selectOptions(doctor, DOCTORS[1]!.id);
    await user.type(screen.getByLabelText(/^Full name/), 'Dr. Unlinked');
    await user.type(screen.getByLabelText(/^Mobile number/), '9876500404');
    await user.click(screen.getByRole('button', { name: 'Send the invite' }));
    expect(await screen.findByText(/Invite sent to \*\*\*\*\*\*0404/)).toBeInTheDocument();
    const call = server.called('POST /api/v1/members/me/staff-invites')[0]!;
    expect(call.body).toEqual({ role: 'DOCTOR', full_name: 'Dr. Unlinked', phone: '9876500404',
      doctor_id: DOCTORS[1]!.id });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('staff_invite_revoke_confirms', async () => {
    const user = userEvent.setup();
    const server = setup();
    const route = `POST /api/v1/members/me/staff-invites/${INVITES[0]!.id}/revoke`;
    server.on(route, () => json(200, { id: INVITES[0]!.id, revoked_at: '2026-12-03T09:00:00Z',
      used_at: null } satisfies StaffInviteRevoked));
    renderAt('/settings/people');
    await user.click(await screen.findByRole('button', { name: 'Withdraw the invite for Ravi New' }));
    const dialog = await screen.findByRole('dialog');
    expect(server.called(route)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Withdraw the invite' }));
    await waitFor(() => expect(server.called(route)).toHaveLength(1));
  });

  test('people_page_is_axe_clean', async () => {
    setup();
    const { container } = renderAt('/settings/people');
    await screen.findByText('******0202');
    await expectNoAxeViolations(container);
  });
});
