import type { Attention } from '../api/types';

/** Why an order needs the clinic's attention (backend/app/orders/states.py:Attention). */
export const ATTENTION_TEXT: Record<Attention, string> = {
  AWAITING_PATIENT_TOO_LONG: 'The patient has not chosen or confirmed a lab for a long time.',
  NOT_ACCEPTED_IN_TIME: 'The lab did not accept this order in time.',
  LAB_DECLINED: 'The lab declined this order.',
  LAB_UNAVAILABLE: 'The chosen lab is not taking orders now.',
  LAB_RELEASED: 'The lab gave this order back after accepting it.',
  RECOLLECTION_NEEDED: 'The lab needs a new sample from the patient.',
  ACCEPTED_NO_PROGRESS: 'The lab accepted this order but has not collected a sample yet.',
  LAB_DID_NOT_RESPOND: 'The lab did not respond to this order.',
  TIMER_FAILED: "Our system could not process this order's reminders — support has been told.",
  CRITICAL_RESULT: 'A critical result has not been acknowledged yet.',
  REPORT_OVERDUE: 'The sample was collected but the report is late.',
  REPORT_CORRECTED: 'The lab corrected a report — look at the new version.',
  TEST_NOT_PERFORMED: 'The lab could not perform a test.',
  REPORT_WITHDRAWN: 'The lab withdrew a report as entered in error.',
  LATE_RESULT: 'A result arrived after the order was completed.',
};
