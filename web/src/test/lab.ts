/** Fixtures for the lab pages (fictional). */
import type { LabOrderOutB7 } from '../api/b7-types';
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

// ------------------------------------------------------------------------------------------- orders and reports

export const LAB_ORDER_ID = '0d000000-0000-4000-8000-0000000000b1';
/** The signed-in lab's member id (LADMIN_M / LSTAFF_M belong to the same lab in these fixtures). */
export const OWN_LAB = { id: String(LADMIN_M.member_id), name: 'City Lab' };
export const OTHER_LAB = { id: '0a000000-0000-4000-8000-0000000000ff', name: 'Other Lab' };

export function labOrder(over: Partial<LabOrderOutB7> = {}): LabOrderOutB7 {
  return {
    id: LAB_ORDER_ID, short_ref: 'ABCD1234', order_kind: 'LAB', status: 'SAMPLE_COLLECTED',
    status_changed_at: '2026-12-03T05:00:00Z', urgency: 'ROUTINE',
    tests: [{ code: 'CBC', name: 'Complete blood count' }, { code: 'HBA1C', name: 'HbA1c' }],
    clinical_note: null, fasting: null, pregnancy: null, lmp_date: null,
    patient: { full_name: 'Meera Iyer', birth_date: null, age_years: 41, sex: 'FEMALE', phone_mask: '98xxxxxx11',
      phone: '+919812300011' },
    doctor: { full_name: 'Dr. Asha Rao', council: 'NMC', registration_number: 'N/1' },
    clinic: { id: 'c1100000-0000-4000-8000-0000000000c1', name: 'Sunrise Clinic' },
    ordered_through: null, no_doctor: false, patient_is_minor: null, choice_mode: 'PATIENT_CHOSE_IN_CLINIC',
    chosen_by: 'PATIENT', sent_at: '2026-12-03T04:00:00Z', total_price_paise: 80000, prices: [],
    recollection_reason: null, recollection_note: null, recollections: 0, tests_reported: [], tests_pending: ['CBC', 'HBA1C'],
    tests_not_performed: [], reports: [], critical_alert: null, overdue: false, ...over,
  };
}

export function labReport(over: Partial<Schemas['ReportOut']> = {}): Schemas['ReportOut'] {
  return {
    id: 'a0000000-0000-4000-8000-000000000001', version: 1, kind: 'ORIGINAL', status: 'CURRENT',
    tests: ['CBC'], file_id: 'f0000000-0000-4000-8000-000000000001', size_bytes: 2048, critical: false,
    critical_ticked: false, completes_order: false, comment: null, corrects_report_id: null, correction_reason: null,
    correction_note: null, superseded_at: null, superseded_by_report_id: null, lab: OWN_LAB,
    created_at: '2026-12-03T06:00:00Z',
    values: [{ test_code: 'HB', analyte: null, loinc_code: null, value_quantity: '13.50', comparator: null, value_text: null,
      unit: 'g/dL', reference_low: '12.0', reference_high: '15.5', reference_text: null, flag: 'NORMAL',
      interpretation: 'N', comment: null }],
    repeated_tests: [], corrected_later: [], withdrawn_at: null, withdrawal_reason: null, withdrawal_note: null,
    interpreter: null, conclusion: null, ...over,
  };
}

export function labResults(over: Partial<Schemas['ResultsOut']> = {}): Schemas['ResultsOut'] {
  return { order_id: LAB_ORDER_ID, status: 'SAMPLE_COLLECTED', tests_reported: [], tests_pending: ['CBC', 'HBA1C'],
    tests_not_performed: [], complete: false, reports: [], critical_alerts: [], ...over };
}

export function criticalAlert(over: Partial<Schemas['CriticalAlertOut']> = {}): Schemas['CriticalAlertOut'] {
  return { id: 'ca000000-0000-4000-8000-000000000001', report_id: labReport().id, raised_at: '2026-12-03T06:00:00Z',
    escalate_due_at: '2026-12-03T06:30:00Z', escalated_at: null, acknowledged_at: null, acknowledged_role: null,
    escalated_to: 0, escalation_reached_nobody: false, closed_reason: null, no_doctor: false, ...over };
}
