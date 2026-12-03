import type { ApiError } from '../../api/errors';
import { PT } from '../../text/patient';
import { messageOf } from '../../ui/useWrite';

/** The order changed under the page (the lab accepted, a sample was taken…): re-read it, say so in plain words. */
export function isStale(e: ApiError): boolean {
  return e.status === 409 && (e.code === 'ORDER_STATE_CONFLICT' || e.code === 'NOTHING_TO_CONFIRM');
}

/**
 * A refusal in the patient's words (web review r1, API-26): the API's integrator sentences ("An order that is
 * SAMPLE_COLLECTED cannot be cancelled") never reach the patient.
 */
export function patientMessage(e: ApiError): string {
  return isStale(e) ? PT.stale : messageOf(e);
}
