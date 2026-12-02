import type { ReportOut, ValueOut } from '../api/types';

/** Put into every free-text field the API may carry; a patient page or a withdrawn marker must never show it. */
export const SENTINEL = 'ZZ-SENTINEL-NOTE-7Q';

export function value(over: Partial<ValueOut> = {}): ValueOut {
  return {
    test_code: 'K', analyte: null, loinc_code: '2823-3', value_quantity: '4.1', comparator: null, value_text: null,
    unit: 'mmol/L', reference_low: '3.5', reference_high: '5.0', reference_text: null, flag: 'NORMAL',
    interpretation: null, comment: null, ...over,
  };
}

/** A value whose every free-text field holds the SENTINEL. */
export function sentinelValue(over: Partial<ValueOut> = {}): ValueOut {
  return value({ comment: SENTINEL, interpretation: SENTINEL, ...over });
}

/** A report whose every free-text field (comment, correction_note, withdrawal_note, conclusion, interpreter.name, the
 *  values' comment and interpretation) holds the SENTINEL. */
export function sentinelReport(over: Partial<ReportOut> = {}): ReportOut {
  return {
    id: '3f1e2d3c-0000-4000-8000-000000000001', version: 1, kind: 'ORIGINAL', status: 'CURRENT', tests: ['K'],
    file_id: null, size_bytes: null, critical: false, critical_ticked: false, completes_order: true,
    comment: SENTINEL, corrects_report_id: null, correction_reason: null, correction_note: SENTINEL,
    superseded_at: null, superseded_by_report_id: null, withdrawal_note: SENTINEL, withdrawal_reason: null,
    withdrawn_at: null, conclusion: SENTINEL, interpreter: { name: SENTINEL, registration_number: 'X-1', hpr_id: null },
    lab: { id: '3f1e2d3c-0000-4000-8000-0000000000aa', name: 'Test Lab' },
    created_at: '2026-12-03T08:35:00Z', values: [sentinelValue()], corrected_later: [], repeated_tests: [],
    ...over,
  };
}
