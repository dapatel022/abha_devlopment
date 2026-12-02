import type { CancelReason, CorrectionReason, DeclineReason, NotPerformedReason, RecollectionReason, ReleaseReason,
  WithdrawalReason } from '../api/types';

export const CANCEL_REASON_TEXT: Record<CancelReason, string> = {
  PATIENT_REQUEST: 'The patient asked to cancel',
  ORDERED_IN_ERROR: 'Ordered in error',
  DUPLICATE: 'A duplicate of another order',
  OTHER: 'Another reason',
};

export const DECLINE_REASON_TEXT: Record<DeclineReason, string> = {
  TEST_NOT_AVAILABLE: 'A test is not available at this lab',
  NO_CAPACITY: 'The lab has no capacity now',
  CANNOT_COLLECT_SAMPLE: 'The lab cannot collect the sample',
  OTHER: 'Another reason',
};

export const RELEASE_REASON_TEXT: Record<ReleaseReason, string> = {
  CANNOT_COLLECT_SAMPLE: 'The lab cannot collect the sample',
  TEST_NOT_AVAILABLE: 'A test is not available at this lab',
  NO_CAPACITY: 'The lab has no capacity now',
  PATIENT_DID_NOT_ATTEND: 'The patient did not come to the lab',
  OTHER: 'Another reason',
};

export const RECOLLECTION_REASON_TEXT: Record<RecollectionReason, string> = {
  SAMPLE_INSUFFICIENT: 'Not enough sample',
  SAMPLE_HAEMOLYSED: 'The sample was haemolysed',
  SAMPLE_CLOTTED: 'The sample clotted',
  SAMPLE_DAMAGED: 'The sample was damaged',
  WRONG_CONTAINER: 'The sample was in the wrong container',
  OTHER: 'Another reason',
};

export const NOT_PERFORMED_REASON_TEXT: Record<NotPerformedReason, string> = {
  SAMPLE_UNSUITABLE: 'The sample was not suitable',
  RECOLLECTION_NOT_POSSIBLE: 'A new sample could not be collected',
  PATIENT_DID_NOT_RETURN: 'The patient did not come back',
  TEST_UNAVAILABLE: 'The test is not available',
  OTHER: 'Another reason',
};

export const WITHDRAWAL_REASON_TEXT: Record<WithdrawalReason, string> = {
  WRONG_PATIENT: 'Entered for the wrong patient',
  WRONG_ORDER: 'Entered on the wrong order',
  WRONG_FILE: 'The wrong file was attached',
  DUPLICATE: 'A duplicate of another report',
  OTHER: 'Another reason',
};

export const CORRECTION_REASON_TEXT: Record<CorrectionReason, string> = {
  VALUE_ERROR: 'A value was wrong',
  TRANSCRIPTION_ERROR: 'A value was copied wrongly',
  WRONG_REFERENCE_RANGE: 'The reference range was wrong',
  RETESTED: 'The sample was tested again',
  ADDED_INFORMATION: 'Information was added',
  OTHER: 'Another reason',
};
