/** Fixtures for the clinic's order page and results (fictional). */
import type { Schemas } from '../api/types';
import { fakeServer, json, type Handler } from './server';
import { DOCTOR_M, me, storeSession } from './people';

export const ORDER_ID = '0d000000-0000-4000-8000-0000000000c1';
export const LAB = { id: '1ab00000-0000-4000-8000-0000000000c2', name: 'City Lab' };

export function send(over: Partial<Schemas['SendOut']> = {}): Schemas['SendOut'] {
  return { seq_no: 1, lab: LAB, choice_mode: 'PATIENT_CHOSE_IN_CLINIC', chosen_by: 'PATIENT',
    evidence: 'CLINIC_RECORDED_PATIENT_CHOICE', evidence_actor_type: 'DASHBOARD_USER', evidence_actor: 'user:1',
    sent_at: '2026-12-03T04:00:00Z', ended_at: null, end_reason: null, decline_reason: null, decline_note: null,
    release_reason: null, release_note: null, recollection_reason: null, recollection_note: null, recollections: 0,
    total_price_paise: 80000, total_price_rupees: '800.00',
    prices: [{ code: 'CBC', price_paise: 30000, price_rupees: '300.00' }, { code: 'HBA1C', price_paise: 50000, price_rupees: '500.00' }],
    ...over };
}

export function event(seq: number, over: Partial<Schemas['EventOut']> = {}): Schemas['EventOut'] {
  return { seq, kind: 'STATUS_CHANGED', from_status: null, to_status: 'SENT', reason: null, recollection_reason: null,
    note: null, lab_id: null, door: 'DASHBOARD', actor_type: 'DASHBOARD_USER', at: '2026-12-03T04:00:00Z', ...over };
}

export function clinicOrder(over: Partial<Schemas['OrderOut']> = {}): Schemas['OrderOut'] {
  return {
    id: ORDER_ID, short_ref: 'ABCD1234', order_kind: 'LAB', status: 'SENT', status_changed_at: '2026-12-03T04:00:00Z',
    urgency: 'URGENT', attention: null, choice_mode: 'PATIENT_CHOSE_IN_CLINIC', chosen_by: 'PATIENT',
    clinic_id: String(DOCTOR_M.member_id), created_at: '2026-12-03T04:00:00Z', critical_unacknowledged: false,
    doctor: { id: 'd0000000-0000-4000-8000-000000000001', full_name: 'Dr. Asha Rao' }, lab: LAB,
    patient_name: 'Meera Iyer', sender_id: String(DOCTOR_M.member_id), door: 'DASHBOARD',
    entered_by_actor_type: 'DASHBOARD_USER',
    tests: [{ code: 'CBC', name: 'Complete blood count' }, { code: 'HBA1C', name: 'HbA1c' }], clinical_note: null,
    patient: { ref: null, full_name: 'Meera Iyer', birth_date: null, age_years: 41, sex: 'FEMALE', phone_mask: '98xxxxxx11',
      abha_mask: 'xx-xxxx-xxxx-1234', abha_checksum_valid: true, abha_verified: false, abha_address_mask: null },
    suggested_lab: null, chosen_at: '2026-12-03T04:00:00Z', cancel_reason: null, event_seq: 2, fasting: null,
    pregnancy: null, lmp_date: null, sends: [send()],
    events: [event(1, { to_status: 'SENT' })],
    results: null, critical_alert: null, family: null, open_flags: [],
    viewer_actions: { may_cancel: true, may_resend: true, may_acknowledge: true, may_correct_abha: true },
    ...over,
  };
}

export function abhaView(over: Partial<Schemas['AbhaOut']> = {}): Schemas['AbhaOut'] {
  return { can_add: true, reason: null, question: null, message: 'A SERVER MESSAGE about ABHA.', decision: null,
    recorded_at: null, publish_status: null, abha_mask: 'xx-xxxx-xxxx-1234', consent_basis: null, abha_verified: false,
    abha_address_mask: null, patient_answered: false, abha_binding: 'NOT_CONFIRMED', ...over };
}

/** A clinic person signed in (a doctor unless `m`), the order page's reads answered, plus `handlers`. */
export function clinicServer(handlers: Record<string, Handler>, opts: { m?: Schemas['MembershipOut']; order?: Schemas['OrderOut'];
  seq?: () => Schemas['OrderSeq'] } = {}) {
  const m = opts.m ?? DOCTOR_M;
  storeSession({ membershipId: m.id });
  const order = opts.order ?? clinicOrder();
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([m])),
    'GET /api/v1/members/me': () => json(200, { kind: 'CLINIC', verification_status: 'APPROVED', suspended: false,
      reverification_fields: [], reverification_required: false } satisfies Partial<Schemas['MemberProfileOut']>),
    'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
    [`GET /api/v1/orders/${ORDER_ID}`]: () => json(200, order),
    [`GET /api/v1/orders/${ORDER_ID}/seq`]: () => json(200, opts.seq ? opts.seq()
      : { event_seq: order.event_seq, critical_unacknowledged: order.critical_unacknowledged } satisfies Schemas['OrderSeq']),
    [`GET /api/v1/orders/${ORDER_ID}/abha`]: () => json(200, abhaView()),
    ...handlers,
  });
}

export const R1 = 'a0000000-0000-4000-8000-0000000000e1';
export const R2 = 'a0000000-0000-4000-8000-0000000000e2';

export function clinicValue(over: Partial<Schemas['ValueOut']> = {}): Schemas['ValueOut'] {
  return { test_code: 'HB', analyte: null, loinc_code: null, value_quantity: '13.50', comparator: null, value_text: null,
    unit: 'g/dL', reference_low: '12.0', reference_high: '15.5', reference_text: null, flag: 'NORMAL', interpretation: 'N',
    comment: null, ...over };
}

export function clinicReport(over: Partial<Schemas['ReportOut']> = {}): Schemas['ReportOut'] {
  return { id: R1, version: 1, kind: 'ORIGINAL', status: 'CURRENT', tests: ['CBC'], file_id: 'f0000000-0000-4000-8000-0000000000e1',
    size_bytes: 2048, critical: false, critical_ticked: false, completes_order: false, comment: null,
    corrects_report_id: null, correction_reason: null, correction_note: null, superseded_at: null,
    superseded_by_report_id: null, lab: LAB, created_at: '2026-12-03T06:00:00Z', values: [clinicValue()],
    repeated_tests: [], corrected_later: [], withdrawn_at: null, withdrawal_reason: null, withdrawal_note: null,
    interpreter: null, conclusion: null, ...over };
}

export function clinicResults(over: Partial<Schemas['ResultsOut']> = {}): Schemas['ResultsOut'] {
  return { order_id: ORDER_ID, status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'],
    tests_not_performed: [], complete: false, reports: [clinicReport()], critical_alerts: [], ...over };
}

export function clinicAlert(over: Partial<Schemas['CriticalAlertOut']> = {}): Schemas['CriticalAlertOut'] {
  return { id: 'ca000000-0000-4000-8000-0000000000e1', report_id: R1, raised_at: '2026-12-03T06:00:00Z',
    escalate_due_at: '2026-12-03T06:30:00Z', escalated_at: null, acknowledged_at: null, acknowledged_role: null,
    escalated_to: 0, escalation_reached_nobody: false, closed_reason: null, no_doctor: false, ...over };
}

/**
 * Web review r3 (AA-1): the order's `results` summary exactly as the API builds it from the same rows
 * (backend/app/results/service.py results_summary; orders/service.py _results_summary): every report row counted,
 * the CURRENT ones (neither superseded nor withdrawn) by id in version order, the pending tests — sent while the order
 * is REPORT_READY or COMPLETED, or IN_TESTING once any report exists (all withdrawn); otherwise null.
 */
export function summaryOf(results: Schemas['ResultsOut']): Schemas['ResultsSummary'] | null {
  const sent = results.status === 'REPORT_READY' || results.status === 'COMPLETED'
    || (results.status === 'IN_TESTING' && results.reports.length > 0);
  if (!sent) return null;
  const byVersion = [...results.reports].sort((a, b) => a.version - b.version);
  return { tests_reported: results.tests_reported, tests_pending: results.tests_pending, report_count: byVersion.length,
    current_report_ids: byVersion.filter((r) => r.status === 'CURRENT').map((r) => r.id) };
}

/** A clinic order whose status and results summary match `results` (the API's real pairing). */
export function orderWith(results: Schemas['ResultsOut'], over: Partial<Schemas['OrderOut']> = {}): Schemas['OrderOut'] {
  return clinicOrder({ status: results.status, results: summaryOf(results), ...over });
}
