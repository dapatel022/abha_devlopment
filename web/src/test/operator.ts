/** Fixtures for the operator pages (fictional). */
import type { Op } from '../text/operator';
import { fakeServer, json, type Handler } from './server';
import { OPERATOR_M, me, storeSession } from './people';

export const LAB_ID = '1ab00000-0000-4000-8000-0000000000a1';
export const CLINIC_ID = 'c1100000-0000-4000-8000-0000000000c1';

/** An operator signed in, with the API answering `handlers` (plus /auth/me). */
export function operatorServer(handlers: Record<string, Handler>) {
  storeSession({ membershipId: OPERATOR_M.id });
  return fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([OPERATOR_M])), ...handlers });
}

export function memberRow(id: string, name: string, over: Partial<Op['MemberOut']> = {}): Op['MemberOut'] {
  return { id, legal_name: name, kind: 'LAB', verification_status: 'PENDING', suspended: false, channel_confirmed: true,
    created_at: '2026-12-01T08:35:00Z', ...over };
}

export function profile(over: Partial<Op['MemberProfileOut']> = {}): Op['MemberProfileOut'] {
  return {
    id: LAB_ID, kind: 'LAB', legal_name: 'Hill Diagnostics', verification_status: 'APPROVED', suspended: false,
    suspension_reason: null, channel_confirmed: true, created_at: '2026-11-30T08:35:00Z', verified_at: '2026-12-01T05:00:00Z',
    contact: { channel: 'SMS', phone_mask: '98xxxxxx02', email_mask: null },
    address: { line1: '5 Hill Road', line2: 'Floor 2', city: 'Bengaluru', district: 'Bengaluru Urban', state: 'KA', pincode: '560034' },
    ce_registration: { number: 'KA/CE/1', state: 'KA' }, hfr_id: 'IN2900000001', nabl_number: null, nabl_verified: false,
    accepting_orders: true, webhook_url: null, pending_webhook_url: null, pending_abdm_client_id: null,
    pending_changes: null, missing_fields: [], reverification_fields: [], reverification_required: false, ...over,
  };
}

export function memberView(over: Partial<Op['AdminMemberView']> = {}, p: Partial<Op['MemberProfileOut']> = {}): Op['AdminMemberView'] {
  return { profile: profile(p), profile_version: 7, eligibility: {}, verification_note: null, nominated_by_member_id: null,
    doctors: [], evidence: [{ id: 'e0000000-0000-4000-8000-000000000001', kind: 'CE_REGISTRATION', document_name: 'ce.pdf',
      content_type: 'application/pdf', size_bytes: 100, sha256: null, created_at: '2026-12-01T05:00:00Z', doctor_id: null,
      added_by_actor_type: 'DASHBOARD_USER', source: 'MEMBER' }], ...over };
}
