/**
 * When the clinic may text the patient a new link (backend/app/orders/service.py resend_link; web review r2 Z-9 /
 * API2-2). Copied from backend/app/orders/states.py and PINNED by `the_web_resend_states_match_the_backends_rule`
 * (src/pages/clinic/r2.test.tsx reads the Python): a change there fails the web suite.
 * - a CHOICE link while the order waits for its lab (PATIENT_MAY_CHOOSE);
 * - a RESULT link once results exist (WITH_RESULTS), and in IN_TESTING when a report exists (a partial report);
 * - nothing while the lab has the sample without a report, or once the order ended.
 */
import type { Schemas } from '../../api/types';

type Status = Schemas['OrderStatus'];

export const RESEND_CHOICE_STATES: readonly Status[] = ['AWAITING_PATIENT_CHOICE', 'AWAITING_PATIENT_CONFIRMATION', 'SENT'];
export const RESEND_RESULT_STATES: readonly Status[] = ['REPORT_READY', 'COMPLETED'];

/** The one link the route would send now, or null when it would refuse. */
export function resendPurpose(status: Status, reportCount: number): 'CHOICE' | 'RESULT' | null {
  if (RESEND_RESULT_STATES.includes(status) || (status === 'IN_TESTING' && reportCount > 0)) return 'RESULT';
  if (RESEND_CHOICE_STATES.includes(status)) return 'CHOICE';
  return null;
}
