/** Fixtures for the lab pages (fictional). */
import type { Schemas } from '../api/types';
import { fakeServer, json, type Handler } from './server';
import { LADMIN_M, LSTAFF_M, me, storeSession } from './people';

export const LAB_MEMBER_ID = '1ab00000-0000-4000-8000-0000000000b1';

/** The lab's own profile (GET /api/v1/members/me — backend/app/members/profile.py:MemberProfileOut). */
export function labProfile(over: Partial<Schemas['MemberProfileOut']> = {}): Schemas['MemberProfileOut'] {
  return {
    id: LAB_MEMBER_ID, kind: 'LAB', legal_name: 'City Lab', verification_status: 'APPROVED', suspended: false,
    suspension_reason: null, channel_confirmed: true, created_at: '2026-11-30T08:35:00Z', verified_at: '2026-12-01T05:00:00Z',
    contact: { channel: 'SMS', phone_mask: '98xxxxxx02', email_mask: null },
    address: { line1: '5 Hill Road', line2: null, city: 'Bengaluru', district: null, state: 'KA', pincode: '560034' },
    ce_registration: { number: 'KA/CE/1', state: 'KA' }, hfr_id: null, nabl_number: null, nabl_verified: false,
    location: { latitude: 12.9352, longitude: 77.6245 },
    opening_hours: [{ day: 'MON', opens: '07:00', closes: '20:00' }],
    accepting_orders: true, doctors_see_all_clinic_orders: null, app_kind: null, webhook_url: null,
    pending_webhook_url: null, abdm_client_id: null, pending_abdm_client_id: null, pending_changes: null,
    missing_fields: [], reverification_fields: [], reverification_required: false, ...over,
  };
}

/** A lab person signed in (admin unless `staff`), with the shell's reads answered and `handlers` added. */
export function labServer(handlers: Record<string, Handler>, opts: { staff?: boolean; profile?: Partial<Schemas['MemberProfileOut']>;
  reasons?: string[] } = {}) {
  const m = opts.staff ? LSTAFF_M : LADMIN_M;
  storeSession({ membershipId: m.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([m])),
    'GET /api/v1/members/me': () => json(200, labProfile(opts.profile)),
    'GET /api/v1/members/me/eligibility': () => json(200, { can_receive_orders: (opts.reasons ?? []).length === 0,
      can_send_orders: null, reasons: opts.reasons ?? [] } satisfies Schemas['EligibilityOut']),
    ...handlers,
  });
}
