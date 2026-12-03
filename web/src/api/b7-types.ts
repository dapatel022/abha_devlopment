/**
 * Plan WEB B7 fields, HAND-TYPED in this one place (ledger ruling, tasks A12/A13/A15/A16). B7 is in the backend's
 * working tree but not committed, and the same working tree carries other uncommitted Part B changes (B9's patient
 * results shape among them) whose web half is not built: regenerating `schema.d.ts` now would break unrelated pages.
 * Each shape below was copied from the types `npm run api:types` generates from that working tree (2026-12-03) —
 * backend/app/orders/schemas.py (`OrderOut.open_flags`, `ViewerActions`, `OrderSeq`) and
 * backend/app/orders/router_lab.py (`LabOrderOut.short_ref`, `LabOrderSeq`).
 * WHEN B7 IS COMMITTED: run `npm run api:types`, delete this file, and replace each import with the generated type —
 * `tsc` then shows every use.
 */
import type { Schemas } from './types';

/** What THIS caller may do with the order — computed by the server from the checks the action routes use. */
export interface ViewerActions {
  may_acknowledge: boolean;
  may_cancel: boolean;
  may_correct_abha: boolean;
  may_resend: boolean;
}

/** GET /api/v1/orders/{id} with B7: every outstanding attention kind (D-7 priority order) and the viewer's actions. */
export type OrderOutB7 = Schemas['OrderOut'] & {
  open_flags: Array<Schemas['Attention']>;
  viewer_actions?: ViewerActions | null;
};

/** GET /api/v1/orders/{id}/seq — patient-free, not audited, never reads results. */
export interface OrderSeq {
  critical_unacknowledged: boolean;
  event_seq: number;
}

/** GET /api/v1/lab/orders/{id} with B7: the order's short reference. */
export type LabOrderOutB7 = Schemas['LabOrderOut'] & { short_ref: string };

/** GET /api/v1/lab/orders/{id}/seq — 404 when the order is no longer at this lab. */
export interface LabOrderSeq {
  event_seq: number;
}
