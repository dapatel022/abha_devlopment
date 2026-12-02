/**
 * Types for the OPERATOR routes whose handler answers a plain dict (no response model, so no generated type).
 * Every other operator route is typed from the backend's own models in `operator-schema.d.ts` (`npm run api:types`).
 * Each interface names the handler it was read from (rule 15). `npm run api:types` fails when an operator route answers
 * a plain dict and its "METHOD /path" line is missing below — a new route cannot slip by untyped.
 * UUIDs, dates and date-times arrive as JSON strings.
 */

type Uuid = string;
type IsoDateTime = string;

// ------------------------------------------------------------------ critical alerts (results)

/** GET /api/v1/admin/critical-alerts — backend/app/results/router.py:critical_alerts_needing_the_operator
 *  → app/results/critical.py:operator_list. Ids and times only: the operator never reads the order. */
export interface OperatorCriticalAlert {
  order_id: Uuid;
  reason: 'UNREACHED' | 'FAILING';
  /** The alert's RAISE time (hourly retries never move it). */
  since: IsoDateTime;
  kind: 'DOCTOR_ORDER' | 'NO_DOCTOR';
}
export interface OperatorCriticalAlerts { items: OperatorCriticalAlert[] }

// ------------------------------------------------------------------ ABDM (app/abdm/router_admin.py)

export type AbdmHostState = 'OK' | 'PAUSED' | 'BLOCKED' | 'CLOCK_SKEW';
export type AbdmRequestStatus = 'QUEUED' | 'SENDING' | 'ACCEPTED' | 'ANSWERED' | 'DONE' | 'FAILED' | 'DROPPED_BY_GATE'
  | 'NO_ANSWER' | 'EXPIRED_THROTTLED';
export type LabReadinessMissing = 'NOT_APPROVED' | 'NO_HFR_ID' | 'NO_HIP_NAME' | 'BRIDGE_NOT_LINKED' | 'NO_DPA';

/** GET /api/v1/admin/abdm/status — router_admin.py:status (hosts from app/abdm/backoff.py:host_status,
 *  clock_skew from app/abdm/clock.py:in_episode). */
export interface AbdmStatus {
  enabled: boolean;
  environment: string;
  hosts: Record<string, AbdmHostState>;
  clock_skew: boolean;
  host_db_clock_gap_seconds: number;
  requests: Record<AbdmRequestStatus, number>;
  dropped_last_24h: Record<string, number>;
  waiting_publications: number;
  callback_token_verify: boolean;
}

/** GET /api/v1/admin/abdm/labs — router_admin.py:labs (+ _hfr_id_conflict; readiness from app/abdm/readiness.py). */
export interface AbdmLabRow {
  member_id: Uuid;
  facility_id: string | null;
  ready: boolean;
  missing: LabReadinessMissing[];
  hip_name_set: boolean;
  bridge_is_hip: boolean;
  bridge_checked_at: IsoDateTime | null;
  dpa_recorded: boolean;
  hfr_id_conflict: { hfr_id: string; held_by: Uuid } | null;
}
export interface AbdmLabs { items: AbdmLabRow[]; total: number }

/** PUT /api/v1/admin/abdm/labs/{member_id} — router_admin.py:set_lab_profile. */
export interface AbdmLabProfileSaved { member_id: Uuid; ready: boolean; missing: LabReadinessMissing[] }

/** POST /api/v1/admin/abdm/bridge/check — router_admin.py:bridge_check. */
export interface AbdmBridgeChecked { labs_as_hip: number; labs_changed: number }

/** POST /api/v1/admin/abdm/bridge/url — router_admin.py:bridge_url. */
export interface AbdmBridgeUrlQueued { request_id: Uuid }

/** GET /api/v1/admin/abdm/callbacks — router_admin.py:callbacks (`status` DROPPED | FAILED, optional `since`). */
export interface AbdmCallbackRow {
  id: Uuid;
  kind: string;
  status: 'PENDING' | 'DONE' | 'DROPPED' | 'FAILED';
  drop_reason: string | null;
  facility_header: string | null;
  received_at: IsoDateTime;
  request_id: Uuid | null;
  response_request_id: Uuid | null;
  attempts: number;
  last_error: string | null;
}
export interface AbdmCallbacks { items: AbdmCallbackRow[]; total: number }

/** GET /api/v1/admin/abdm/requests — router_admin.py:requests
 *  (`status` FAILED | NO_ANSWER | DROPPED_BY_GATE | EXPIRED_THROTTLED). */
export interface AbdmRequestRow {
  id: Uuid;
  op: string;
  status: AbdmRequestStatus;
  facility_id: string | null;
  order_id: Uuid | null;
  attempts: number;
  http_status: number | null;
  error_code: string | null;
  error_action: string | null;
  last_error: string | null;
  created_at: IsoDateTime;
  sent_at: IsoDateTime | null;
  retry_of_request_id: Uuid | null;
}
export interface AbdmRequests { items: AbdmRequestRow[]; total: number }

/** POST /api/v1/admin/abdm/requests/{request_id}/retry — router_admin.py:retry (its RetryOut model is returned
 *  through the idempotency helper, so FastAPI publishes no schema for it). Needs an Idempotency-Key. */
export interface AbdmRetried { request_id: Uuid; retry_of_request_id: Uuid }

/** GET /api/v1/admin/abdm/linked-then-withdrawn — router_admin.py:linked_then_withdrawn (WRONG_PATIENT first). */
export interface AbdmLinkedThenWithdrawnRow {
  care_context_id: Uuid;
  order_id: Uuid;
  lab_id: Uuid;
  root_report_id: Uuid;
  withdrawal_reason: string | null;
  at: IsoDateTime;
}
export interface AbdmLinkedThenWithdrawn { items: AbdmLinkedThenWithdrawnRow[]; total: number }

/** GET /api/v1/admin/abdm/declined-after-link — router_admin.py:declined_after_link. */
export interface AbdmDeclinedAfterLinkRow { care_context_id: Uuid; order_id: Uuid; lab_id: Uuid; at: IsoDateTime }
export interface AbdmDeclinedAfterLink { items: AbdmDeclinedAfterLinkRow[]; total: number }

/** POST /api/v1/admin/abdm/orders/{order_id}/wrong-abha — router_admin.py:wrong_abha
 *  → app/abdm/correction.py:mark_wrong_abha. Body: { reason_code }. */
export type WrongAbhaReason = 'ANOTHER_PERSONS_ABHA' | 'PATIENT_REPORTED' | 'SENDER_REPORTED' | 'LAB_REPORTED';
export interface WrongAbhaMarked {
  order_id: Uuid;
  care_contexts_marked: number;
  bindings_released: number;
  transfers_cancelled: number;
  abdm_unlink: 'NOT_SENT_PART_B';
}
