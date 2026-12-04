/** Fixtures for the patient's pages (fictional). */
import type { Schemas, ValueOut } from '../api/types';
import { value } from './sentinels';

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
    ordered_through: null, results_available: false,
    // B2: the API's own sentences (`backend/app/orders/router_patient.py:_view`), rendered as sent.
    ordered_by_text: 'Ordered by Dr Asha Rao', for_adult_relative: false,
    ask_about_text: 'your clinic',
    get_new_link_text: 'To get a new link, press "Text me a new link" on your order page, or ask your clinic for a new link.',
    consent_basis_text: null, ...over,
  };
}

/** The display names the API sends with the patient's results (B9: `test_names`, `PatientValueOut.test_name`). */
export const PATIENT_TEST_NAMES: Record<string, string> = {
  CBC: 'Complete blood count', HBA1C: 'HbA1c', HB: 'Haemoglobin', WBC: 'White blood cell count', K: 'Potassium',
};

/** The results answer's patient header (B9: from the ORDER's snapshot — first name + initial, birth year or age band). */
export const PATIENT_HEADER = { name: 'Meena T.', birth_year: 1988, age_band: null, short_ref: '0A0A0A0A' } satisfies
  Schemas['PatientHeader'];

/** A patient's value: a lab value plus the test's NAME the API sends with it (never derived on the client). */
export function patientValue(over: Partial<Schemas['PatientValueOut']> = {}): Schemas['PatientValueOut'] {
  const { test_name: name, ...rest } = over;
  const v: ValueOut = value(rest);
  return { ...v, test_name: name ?? PATIENT_TEST_NAMES[v.test_code] ?? `Test named by the API (${v.test_code})` };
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

/**
 * Web review r2 (Z-2 fixture guard): the API's REAL shape of a patient's results — a cumulative report carries NO values
 * for the tests it repeats (backend/app/results/service.py add_report drops them), and `corrected_later` marks only
 * repeated tests. So a report's marked tests are never among its own value codes. Every patient results fixture passes
 * through this; a fixture that breaks the rule throws (a test could otherwise pass on a shape the API never sends).
 */
export function apiShaped(r: Schemas['PatientResultsOut']): Schemas['PatientResultsOut'] {
  for (const report of r.reports) {
    const codes = new Set(report.values.map((v) => v.test_code));
    for (const m of report.corrected_later) {
      if (codes.has(m.test)) {
        throw new Error(`fixture: report ${report.id} marks ${m.test} but also carries a value for it — the API never sends that`);
      }
      if (!report.tests.includes(m.test)) {
        throw new Error(`fixture: report ${report.id} marks ${m.test}, which is not one of its tests`);
      }
    }
  }
  return r;
}
