/**
 * Lab routes that answer a plain dict (no response model), so `schema.d.ts` types them as `unknown`. Each shape is
 * copied from the handler named (rule 15: read the code first).
 */

/** GET /api/v1/lab/abdm/readiness — backend/app/abdm/router_lab.py:readiness. */
export interface LabAbhaReadiness {
  abdm_enabled: boolean;
  ready: boolean;
  /** Codes (NOT_APPROVED, NO_HFR_ID, NO_HIP_NAME, BRIDGE_NOT_LINKED, NO_DPA) — the page shows `explanations` instead. */
  missing: string[];
  /** One sentence per missing input, in the lab's words, written by the server: shown as sent. */
  explanations: string[];
  hfr_id_released: boolean;
  hfr_id_held_for_review: boolean;
  hip_name: string | null;
  bridge_missing_since: string | null;
  linked_records_served: boolean;
}
