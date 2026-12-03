/** Fixtures for the patient's pages (fictional). */
import type { Schemas } from '../api/types';

export const LINK = `onp_${'A'.repeat(43)}`;
export const LINK2 = `onp_${'B'.repeat(43)}`;
export const PSESSION = `onps_${'S'.repeat(43)}`;
export const CHALLENGE = 'c4a11e00-0000-4000-8000-000000000001';
export const MASK = '98xxxxxx01';

export function patientOrder(over: Partial<Schemas['PatientOrderOut']> = {}): Schemas['PatientOrderOut'] {
  return {
    id: '0a0a0a0a-0000-4000-8000-000000000001', short_ref: '0A0A0A0A', status: 'AWAITING_PATIENT_CHOICE',
    tests: [{ code: 'CBC', name: 'Complete blood count' }, { code: 'HBA1C', name: 'HbA1c' }],
    doctor_name: 'Dr Asha Rao', clinic_name: 'Sunrise Clinic', choice_mode: 'ASK_PATIENT', chosen_by: null,
    suggestion: null, lab: null, total_price_rupees: null, prices: [], can_choose_lab: true,
    can_confirm_suggestion: false, can_decide_later: true, can_cancel: true, code_active: false, notice: null,
    ordered_through: null, results_available: false, ...over,
  };
}

export function patientLab(id: string, name: string, km: number, paise: number): Schemas['PatientListItem'] {
  return {
    lab_id: id, name, distance_km: km, total_price_paise: paise, total_price_rupees: (paise / 100).toFixed(2),
    accredited: false, address: { line1: '5 Road', line2: null, city: 'Bengaluru', pincode: '560034' },
    opening_hours: [{ day: 'MON', opens: '08:00', closes: '20:00' }],
    prices: [{ code: 'CBC', price_paise: paise / 2 }, { code: 'HBA1C', price_paise: paise / 2 }],
  };
}

/** The address a texted link opens: `/o#onp_…` (the router itself is given `/o`). */
export function arriveWithLink(token = LINK): void {
  window.history.replaceState(null, '', `/o#${token}`);
}

export function storePatientSession(over: Record<string, unknown> = {}): void {
  sessionStorage.setItem('onp.link', JSON.stringify({ token: LINK, lastActivityAt: Date.now() }));
  sessionStorage.setItem('onp.session', JSON.stringify({ token: PSESSION,
    expiresAt: new Date(Date.now() + 30 * 60_000).toISOString(), lastActivityAt: Date.now(), ...over }));
}
