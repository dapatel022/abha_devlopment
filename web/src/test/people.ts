/** Fixture people and memberships (fictional). */
import type { Schemas } from '../api/types';

export const USER: Schemas['UserOut'] = { id: '11111111-1111-4111-8111-111111111111', full_name: 'Dr Asha Rao', phone_mask: '98xxxxxx01' };

export function membership(id: string, role: string, legal_name: string | null = 'Sunrise Clinic',
  member_kind: string | null = 'CLINIC'): Schemas['MembershipOut'] {
  return { id, member_id: id.replace(/^.{8}/, 'aaaaaaaa'), member_kind, legal_name, role };
}

export const DOCTOR_M = membership('d0c00000-0000-4000-8000-000000000001', 'DOCTOR');
export const STAFF_M = membership('5aff0000-0000-4000-8000-000000000002', 'CLINIC_STAFF');
export const CADMIN_M = membership('cad00000-0000-4000-8000-000000000003', 'CLINIC_ADMIN');
export const LSTAFF_M = membership('1ab50000-0000-4000-8000-000000000004', 'LAB_STAFF', 'City Lab', 'LAB');
export const LADMIN_M = membership('1aba0000-0000-4000-8000-000000000005', 'LAB_ADMIN', 'City Lab', 'LAB');
export const OPERATOR_M = membership('0be00000-0000-4000-8000-000000000006', 'OPERATOR', null, null);

export function me(memberships: Schemas['MembershipOut'][], pending: Schemas['MembershipOut'][] = []): Schemas['Me'] {
  return { user: USER, memberships, pending_memberships: pending };
}

export function storeSession(over: Record<string, unknown> = {}) {
  sessionStorage.setItem('ons.session', JSON.stringify({
    token: 'ons_test_token', expiresAt: new Date(Date.now() + 12 * 3_600_000).toISOString(), membershipId: null,
    lastActivityAt: Date.now(), ...over,
  }));
}
