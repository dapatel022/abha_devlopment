# Plan 04B — Results: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (inline) to implement this plan
> task-by-task, test-first (RED observed before GREEN). Steps use checkbox (`- [ ]`) syntax.

**Goal:** The lab that holds an order uploads the report — a PDF (required) and structured values (optional on the web
page, expected from lab software) — partially (→ `REPORT_READY`) or completely (→ `COMPLETED`), and may later correct a
report with a reason (the earlier one kept, marked superseded). The doctor/clinic (and an authorised EHR) read the
results and download the PDF through a short-lived link issued after authorisation; the patient opens a RESULT link with
an OTP, sees and downloads the report and is asked, per order, whether to add it to their ABHA record (recorded; ABDM is
switched off, so a publish request waits behind the switch). A result the lab marks critical alerts the ordering doctor
at once on every channel; if nobody acknowledges within 30 minutes the clinic's admins are paged and the lab sees "not
yet acknowledged". Report files live encrypted in S3-compatible storage (MinIO locally) and are never publicly readable.

**Architecture:** same single FastAPI service. New module `app/storage/` (`s3.py` — S3 API over httpx with AWS SigV4;
`envelope.py` — per-file data key, AES-256-GCM in segments, key wrapped with Fernet). New module `app/results/`:
`models.py` (report files, reports, report tests, result values, critical alerts, ABHA agreements, file links),
`schemas.py`, `service.py` (upload, add report, correction, views, download links), `critical.py` (raise, acknowledge,
escalate, family hook), `abha.py` (agreement + publish hook), `router_lab.py`, `router.py` (senders), `router_patient.py`,
`router_files.py` (the streamed download). Orders gain: link purpose, `order_events.report_id`, new event kinds,
reasons, attention codes, message templates; the timer sweep gains critical escalation and the result stall.

**Tech stack:** unchanged (Python 3.12, FastAPI 0.165, SQLAlchemy 2 async, Alembic, httpx, cryptography, pytest on real
PostgreSQL 16) **plus MinIO** (container `order-network-minio`, S3 API on 127.0.0.1:9450, console 127.0.0.1:9451).
No new Python dependency.

**Spec:** design §4.1 step 4, §4.2 (family hook), §4.2a, §4.2b, §4.3, §8.2, §9.3, §10. Amendments 2026-11-26 (treated as
current). Binding: R-01, R-03; every "04B" item in `plan-01-carry-forward.md` (table below).

## Global constraints
- Everything from plans 01–04A holds (UTC-aware times; `network_app` role; `DbSession` only; scope from the credential;
  error envelope; literal routes before `/{id}`; typed audit/outbox/webhook payloads; `describe_exception()`; route
  templates in logs; deny-by-default dashboard writes opened with `@write_roles`; NUL check after auth; member → doctor →
  order lock order; transitions only through `service.transition`; database clock for timers).
- Migrations continue from `0035` (`0036_results`). `network_app` gets no DELETE/TRUNCATE on new tables; `abha_agreements`
  and `file_links` usage rows are append-only where stated.
- **No values, names, phones, tokens, units or test names** in logs, audit details, outbox payloads or webhook payloads.
- **Storage:** objects are ciphertext only; MinIO listens on 127.0.0.1; the service holds a restricted MinIO user
  (Get/Put on its own bucket), never the root credentials (`MINIO_ROOT_*` refused in `backend/.env` like the owner URL).

## Review focus
1. **Files are safe at rest and in transit** — raw object bytes are not the PDF; tamper/truncation detected; a
   download needs authorisation, the link expires, an unauthorised member gets 404 → `test_storage_*`, `test_download_*`.
2. **No silent change of a result** — a reported test changes only by a correction with a reason; superseded kept and
   visible → `test_correction_*`, DB index `uq_order_report_tests_current`.
3. **Critical alerts cannot be lost** — every channel at once; escalation timer (idempotent, SKIP LOCKED, poison
   handling); who may acknowledge (R3-3) → `test_critical_*`.
4. **Who sees results** — 04A visibility (doctor own / clinic setting / staff / authorised app), lab only while the order
   is at it, patient only through a RESULT link + OTP for that one order → `test_who_sees_results`.
5. **ABHA agreement honest** — recorded with time and channel; nothing pushed with ABDM off; told plainly when the lab
   has no HFR id → `test_abha_agreement_*`.
6. **Billing derivable** — ORDER_COMPLETED once per order; a correction never counts → `test_usage_*`.

## Obligations from `plan-01-carry-forward.md` (04B)
| Obligation | Where |
|---|---|
| Streaming downloads open their own session (never the request's) | Task 4 — the stream uses NO session; inputs copied inside the request (DONT-DO #36); test asserts no request connection is held while streaming |
| Upload routes raise the 1 MB body limit explicitly per route | Task 3 (`max_body_size` on the upload route only; test: 1 MB elsewhere still 413) |
| Uploads validate their own content: PDF magic bytes, content type, size cap | Task 3 (`%PDF-`, `%%EOF`, `application/pdf`, `REPORT_MAX_BYTES`) |
| The NUL check does not inspect binary bodies | Task 3 (a PDF with NUL bytes uploads; JSON bodies still refuse NUL) |
| Drive REPORT_READY / COMPLETED only through `service.transition` | Task 3 |
| Webhook payload types are an allow-list; result events ids only | Task 3 (`app/payloads.py` "webhook.order" extended) |
| Result webhooks never sent to a de-authorised app (`may_receive`) | Task 3 (test) |
| seq ordering of result events | Task 3 (events through `record_event`) |
| Critical acknowledgement as the doctor via `doctor_for_caller` (R3-3) | Task 5 |
| Critical-alert 30-minute escalation reusing the sweep + retry/poison pattern | Task 5 (`timers._each`) |
| Escalation reaches the ORDERING doctor + clinic admins (not doctors who merely see all) | Task 5 |
| Patient result links: reuse `patients.py` with a link PURPOSE; ABHA agreement asked there (R-03) | Task 4 |
| Widen `resend_link` with a purpose; per-order and per-phone caps shared | Task 4 |
| Results stay with the send that produced them; a lab sees an order only while it is at it (O-9) | Task 3 |
| Usage: ORDER_COMPLETED derivable; a correction never counts again | Task 5 (test) |
| Stall alert for SAMPLE_COLLECTED / IN_TESTING without a report (clinic flag + patient message, never a cancel) | Task 5 |
| Corrected reports (§4.2b): new current version, earlier superseded with reason, doctor/patient/webhook told | Task 3 |
| Recollection after a partial REPORT_READY: decide | Task 3 (ruling R4B-7) |
| Message bodies with live tokens redacted (M-2) | Task 3 (`RESULT_READY`, `RESULT_CORRECTED` in `SECRET_TEMPLATES`) |
| Member lock before doctor lock before order lock | all tasks |
| Family orders: plain patient message — clean hook for plan 05 | Task 5 (`critical.notify_family`) |
| Critical alerts never limited by plan | Task 5 (no plan check on the path; carry-forward to plan 07) |
| New protected column covered by key rotation | Task 1 (`report_files.data_key_encrypted`) |
| "Changes since cursor" feeds | not built (lists use offset pages; web plan) |
| Outbox DONE-row retention / NB-004 | hosting (new rows listed in NB-004) |

## File structure
```
docker-compose.yml (+ minio, minio-init), docker/minio/{init.sh,policy-app.json,policy-test.json}
backend/app/storage/{__init__,s3,envelope}.py
backend/app/results/{__init__,models,schemas,service,critical,abha,router,router_lab,router_patient,router_files}.py
backend/alembic/versions/0036_results.py
backend/tests/{test_storage,test_results_upload,test_results_views,test_patient_results,test_critical_alerts}.py,
              results_helpers.py
scripts/verify/results-check.sh
```

---

### Task 1: Object storage (MinIO, S3 client, envelope encryption)
- Compose: `minio` (pinned digest, 127.0.0.1:9450/9451, volume) + one-shot `minio-init` (`mc`: buckets
  `order-network-reports` and `order-network-reports-test`, anonymous access none, restricted users per bucket).
  Root `.env`: `MINIO_ROOT_USER/PASSWORD`, `MINIO_APP_ACCESS_KEY/SECRET_KEY`, `MINIO_TEST_ACCESS_KEY/SECRET_KEY`;
  `backend/.env`: `STORAGE_*`; `backend/tests/.env`: `TEST_STORAGE_*`. `.env.example` files updated.
- Settings: `STORAGE_ENDPOINT_URL`, `STORAGE_REGION`, `STORAGE_BUCKET`, `STORAGE_ACCESS_KEY`, `STORAGE_SECRET_KEY`,
  `REPORT_MAX_BYTES` (20 MiB), `REPORT_LINK_TTL_SECONDS` (300), `REPORT_FILE_ATTACH_HOURS` (24); `MINIO_ROOT_*` refused
  in the service env file.
- `s3.py`: `put_object`, `get_object_stream`, `head_bucket` — SigV4 (path style), timeouts, no URL in logs.
- `envelope.py`: `encrypt(file_id, plaintext) -> (object_bytes, wrapped_key)`, `decrypt_stream(file_id, chunks,
  wrapped_key)`; format `ONRF1` + 7-byte nonce prefix + 64 KiB segments (+16-byte tag; nonce = prefix ‖ counter ‖ last).
- [ ] RED `test_sigv4_matches_the_aws_example`, `test_round_trip_through_minio_is_ciphertext_at_rest`,
  `test_tampered_or_truncated_object_is_refused`, `test_wrong_file_id_cannot_decrypt`,
  `test_anonymous_read_is_refused`, `test_service_env_refuses_minio_root`, `test_every_encrypted_column_is_covered`.
- [ ] GREEN; suite + ruff; commit.

### Task 2: Result tables and states (migration 0036)
- Tables `report_files`, `order_reports`, `order_report_tests` (current flag + unique index), `result_values`,
  `critical_alerts`, `abha_agreements` (append-only), `file_links`; `patient_links.purpose`; `order_events.report_id`.
- Enum values: event kinds `REPORT_ADDED`, `REPORT_CORRECTED`, `CRITICAL_RESULT`, `CRITICAL_ACKNOWLEDGED`,
  `CRITICAL_ESCALATED`, `RECOLLECTION_REQUESTED`; reason `NO_REPORT_IN_TIME`; attention `CRITICAL_RESULT`,
  `REPORT_OVERDUE`, `REPORT_CORRECTED`; templates `RESULT_READY`, `RESULT_CORRECTED`, `RESULT_OVERDUE`,
  `CRITICAL_RESULT_DOCTOR`, `CRITICAL_RESULT_ESCALATION`, `CRITICAL_RESULT_PATIENT`.
- [ ] RED `test_results_schema_matches_models`, `test_abha_agreements_are_append_only`,
  `test_one_current_report_per_test`, `test_service_cannot_delete_results`.
- [ ] GREEN; suite; commit.

### Task 3: The lab uploads results (partial, final, correction)
- `POST /lab/orders/{id}/report-files` (raw PDF) → `{file_id, size_bytes}`; `POST /lab/orders/{id}/reports`
  `{file_id, tests, values?, critical, comment?}`; `POST /lab/orders/{id}/reports/{report_id}/correction`
  `{file_id, values?, critical, comment?, reason, note?}`; lab view gains reports + critical alert + overdue.
  Partial → REPORT_READY; all tests → COMPLETED. Patient RESULT link sent; webhooks; doctor attention for corrections.
  Recollection after a partial report (R4B-7).
- [ ] RED `test_upload_validates_pdf_and_size`, `test_upload_route_alone_raises_the_body_limit`,
  `test_partial_then_final`, `test_one_report_covering_all_completes`, `test_reported_test_cannot_be_reported_again`,
  `test_correction_supersedes_with_reason`, `test_values_validated_and_fhir_shaped`, `test_api_lab_must_send_values`,
  `test_suspended_lab_still_reports`, `test_lab_that_lost_the_order_cannot_report`,
  `test_result_webhooks_ids_only_and_never_to_deauthorised_app`, `test_recollection_after_partial_report`.
- [ ] GREEN; suite; commit.

### Task 4: Reading results; download links; patient result link; ABHA agreement
- Senders: `GET /orders/{id}/results`, `POST /orders/{id}/results/{report_id}/download-link`; labs: the same under
  `/lab/orders/{id}/…`; patients: `GET /patient/order/results`, `POST /patient/order/results/{report_id}/download-link`,
  `GET|POST /patient/order/abha`; public `GET /files/{token}` streams the decrypted PDF. Resend link with a purpose.
- [ ] RED `test_who_sees_results`, `test_download_link_streams_the_pdf_and_expires`,
  `test_stream_holds_no_request_session`, `test_every_result_read_is_audited`, `test_result_link_opens_one_order`,
  `test_choice_session_cannot_read_results`, `test_resend_result_link_shares_caps`, `test_abha_agreement_recorded`,
  `test_abha_not_possible_without_hfr_or_abha`, `test_publish_hook_is_noop_while_abdm_off`.
- [ ] GREEN; suite; commit.

### Task 5: Critical alerts, escalation, stall, usage, family hook
- Raise on a critical report (attention, doctor SMS if a login phone exists, webhook, lab view); acknowledge
  `POST /orders/{id}/critical-alerts/acknowledge`; escalation in the sweep; result stall; family hook.
- [ ] RED `test_critical_alerts_doctor_on_every_channel`, `test_who_may_acknowledge`,
  `test_escalation_after_window_once_to_admins`, `test_escalation_at_once_when_doctor_unreachable`,
  `test_escalation_timer_skip_locked_and_poison`, `test_lab_sees_not_yet_acknowledged`, `test_family_critical_message`,
  `test_result_stall_alert_once`, `test_usage_order_completed_once_even_after_corrections`, neutrality with reports.
- [ ] GREEN; suite; commit.

### Task 6: Live check and documents
- [ ] `scripts/verify/results-check.sh` (MinIO + API on 8300 + worker): order to ACCEPTED → partial report (PDF + values)
  → REPORT_READY → final → COMPLETED; doctor download link (unauthorised member 404, expired link fails); patient RESULT
  link + OTP from capture, download, ABHA agreement; critical value → doctor SMS + webhook; escalation after a shortened
  window; acknowledgement; correction (superseded kept, notifications); raw MinIO object is not the PDF; rows read back;
  no names/phones/values/tokens in logs, audit, outbox, webhook payloads.
- [ ] Run with orders, catalogue, members-join, foundation checks; stop processes; revoke keys.
- [ ] README (MinIO), `.env.example`, CLAUDE.md, KNOWN-BUGS, DONT-DO (real bugs only), carry-forward (05, 06, 07, web),
  progress row; commit.
