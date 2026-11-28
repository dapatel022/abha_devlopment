"""Plan 07 review round 2 (fix list ``fix-r2.md``: L-1..L-8 and the security / data minors).

★ L-4 — a document number belongs to its OWN kind's counter: ``document_counters.kind`` (INVOICE / CREDIT_NOTE, one kind
  per series); an invoice number comes from an INVOICE counter, a credit-note number from a CREDIT_NOTE counter, and no
  number is used twice across both tables. A counter moves only with its document: a DEFERRED constraint trigger refuses,
  at commit, a counter move with no document of that number inserted in the same transaction.
★ L-5 — statements are inserted only by the issue path: ``billing_mark_issue(lab, month)`` (SECURITY DEFINER, owned by
  the owner role, as are ``billing_issue_marked`` and ``billing_month_rules``, which read the owner-only tables) checks that this transaction holds the EXCLUSIVE billing lock and the month rules, and writes a mark
  into ``billing_issue_marks`` (the service role cannot write that table); the statements trigger requires the mark of
  THIS transaction, the lock, and the month rules again: exactly the lab's next unbilled month (the account's start
  month for its first), never before its start, never after the current India month (``billing_issue_policy`` lets the
  OWNER allow later months on a test database; the service role cannot). A usage link belongs to its statement's lab
  (and so does a credit note it names).
★ L-3 / data M-7 — ``credit_notes.round_off_paise`` (0–99): a credit note that closes what is owed carries the paise
  that equal CGST/SGST cannot reach (and a remainder under ₹1) on a round-off line; ``total = taxable + taxes + round
  off``.
★ security M-1 (NB-028) — billing starts ONLY from the lab's APPROVE decision record (the ``verified_at`` fallback is
  gone); an approved lab with no record gets one, dated by its ``verified_at`` (else its account's creation, else now),
  written by this migration; ``members.verified_at`` is set only to the present by the service role (never back-dated,
  never cleared).
★ security M-3 — an ABHA publication needs the order's LATEST ABHA answer to be AGREED, its root report not withdrawn,
  and a current (released) report on the order.
★ security M-4 — a DELIVERED webhook delivery keeps its ``delivered_at``; PENDING → FAILED only after a recorded failed
  attempt (at least one attempt, unchanged in that update, with an error or a status code) — the dispatcher's own path.
★ data M-2 — a payment reference is unique per (provider, lab, method, reference) among live payments; K-7's
  re-presentation rule applies within that key.
★ spec M-5 — ``tds_awaited``: "TDS deducted, certificate awaited" (append-only, a lab's row).
★ Every new rule that the code's own writes meet is exercised by the suite; the OWNER role (tests' set-up, migrations)
  is exempt from the issue-path, counter and new webhook rules — it can drop any trigger anyway.

Revision ID: 0055_money_round2
Revises: 0054_money_round1
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0055_money_round2"
down_revision = "0054_money_round1"
branch_labels = None
depends_on = None

#: FROZEN copy of app.billing.models.BILLING_LOCK (tests/test_billing_schema.py compares 0052's copy with it).
BILLING_LOCK = 0x4F4E424C
SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
XACT = "pg_catalog.pg_current_xact_id()::text::bigint"
IS_OWNER = ("current_user = (SELECT pg_catalog.pg_get_userbyid(c.relowner) FROM pg_catalog.pg_class c "
            "WHERE c.oid = TG_RELID)")


def _raise(message: str) -> str:
    return f"RAISE EXCEPTION '{message}' USING ERRCODE = 'check_violation';"


def _number(next_no: str) -> str:
    """The document number a counter value stands for: SERIES/YYYY/00042 (5 digits at least, never truncated)."""
    return (f"NEW.series || '/' || pg_catalog.substr(NEW.financial_year, 3, 2) || pg_catalog.substr(NEW.financial_year, "
            f"6, 2) || '/' || CASE WHEN pg_catalog.length(({next_no})::text) < 5 THEN pg_catalog.lpad(({next_no})::text, "
            f"5, '0') ELSE ({next_no})::text END")


# ---------------------------------------------------------------------------------------------- functions as of 0055
NUMBER_FROM_COUNTER = f"""
    CREATE OR REPLACE FUNCTION public.billing_number_from_counter(no text, fy text, want_kind text) RETURNS void
    LANGUAGE plpgsql {SEARCH_PATH} AS $$
    DECLARE
        parts text[];
    BEGIN
        parts := pg_catalog.regexp_match(no, '^([A-Z]{{1,4}})/([0-9]{{4}})/([0-9]{{5,}})$');
        IF parts IS NULL OR parts[2] <> pg_catalog.substr(fy, 3, 2) || pg_catalog.substr(fy, 6, 2)
                OR NOT EXISTS (SELECT 1 FROM public.document_counters c WHERE c.series = parts[1]
                               AND c.financial_year = fy AND c.next_no = parts[3]::integer + 1) THEN
            {_raise("a document number comes from its counter")}
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.document_counters c WHERE c.series = parts[1] AND c.financial_year = fy
                       AND c.kind = want_kind) THEN
            {_raise("a document number comes from its own kind''s counter (invoices and credit notes have their own series)")}
        END IF;
        IF EXISTS (SELECT 1 FROM public.statements s WHERE s.invoice_no = no)
                OR EXISTS (SELECT 1 FROM public.credit_notes c WHERE c.credit_note_no = no) THEN
            {_raise("a document number is used once across invoices and credit notes")}
        END IF;
    END $$"""

LOCK_HELD = f"""
    CREATE OR REPLACE FUNCTION public.billing_lock_held() RETURNS boolean LANGUAGE sql VOLATILE {SEARCH_PATH} AS $$
        SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks l WHERE l.locktype = 'advisory'
                       AND l.pid = pg_catalog.pg_backend_pid() AND l.mode = 'ExclusiveLock' AND l.granted
                       AND l.classid = '0'::oid AND l.objid = '{BILLING_LOCK}'::oid AND l.objsubid = 1)
    $$"""

MONTH_RULES = f"""
    CREATE OR REPLACE FUNCTION public.billing_month_rules(lab uuid, month date) RETURNS void LANGUAGE plpgsql
    SECURITY DEFINER {SEARCH_PATH} AS $$
    DECLARE
        start_month date;
        last_billed date;
        expected date;
        later_allowed boolean;
    BEGIN
        SELECT a.billing_start_month INTO start_month FROM public.lab_billing_accounts a WHERE a.lab_member_id = lab;
        SELECT max(s.billing_month) INTO last_billed FROM public.statements s WHERE s.lab_member_id = lab;
        expected := CASE WHEN last_billed IS NULL THEN start_month
                         ELSE (last_billed + interval '1 month')::date END;
        later_allowed := coalesce((SELECT p.future_months_allowed FROM public.billing_issue_policy p WHERE p.id = 1),
                                  false);
        IF start_month IS NULL OR month IS DISTINCT FROM expected OR month < start_month
                OR (month > public.india_month(pg_catalog.now()) AND NOT later_allowed) THEN
            {_raise("a statement is for the lab''s next unbilled month: never a later month, never one after the "
                    "current India month, never one before its billing start")}
        END IF;
    END $$"""

MARK_ISSUE = f"""
    CREATE OR REPLACE FUNCTION public.billing_mark_issue(lab uuid, month date) RETURNS void LANGUAGE plpgsql
    SECURITY DEFINER {SEARCH_PATH} AS $$
    BEGIN
        IF NOT public.billing_lock_held() THEN
            {_raise("a statement is issued only under the exclusive billing lock")}
        END IF;
        PERFORM public.billing_month_rules(lab, month);
        INSERT INTO public.billing_issue_marks (xact, lab_member_id, billing_month) VALUES ({XACT}, lab, month)
            ON CONFLICT DO NOTHING;
    END $$"""

ISSUE_MARKED = f"""
    CREATE OR REPLACE FUNCTION public.billing_issue_marked(lab uuid, month date) RETURNS boolean LANGUAGE sql VOLATILE
    SECURITY DEFINER {SEARCH_PATH} AS $$
        SELECT EXISTS (SELECT 1 FROM public.billing_issue_marks m WHERE m.xact = {XACT} AND m.lab_member_id = lab
                       AND m.billing_month = month)
    $$"""

STATEMENTS_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.statements_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    BEGIN
        NEW.issue_xact := {XACT};
        IF NOT ({IS_OWNER}) THEN
            IF NOT public.billing_lock_held() OR NOT public.billing_issue_marked(NEW.lab_member_id, NEW.billing_month)
                    THEN
                {_raise("a statement is inserted only by the issue path (this transaction''s issue mark, under the "
                        "exclusive billing lock)")}
            END IF;
            PERFORM public.billing_month_rules(NEW.lab_member_id, NEW.billing_month);
        END IF;
        IF NEW.invoice_no IS NOT NULL THEN
            PERFORM public.billing_number_from_counter(NEW.invoice_no, NEW.financial_year, 'INVOICE');
        END IF;
        RETURN NEW;
    END $$"""

CREDIT_NOTES_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.credit_notes_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    DECLARE
        invoice record;
        carried bigint;
    BEGIN
        PERFORM pg_catalog.pg_advisory_xact_lock({BILLING_LOCK});
        NEW.issue_xact := {XACT};
        SELECT s.lab_member_id, s.kind, s.total_paise INTO invoice FROM public.statements s
            WHERE s.id = NEW.against_statement_id;
        IF invoice.lab_member_id IS DISTINCT FROM NEW.lab_member_id THEN
            {_raise("a credit note belongs to its invoice''s lab")}
        END IF;
        IF invoice.kind = 'STATEMENT' THEN
            {_raise("a credit note needs a money-due invoice")}
        END IF;
        SELECT coalesce(sum(c.total_paise), 0) INTO carried FROM public.credit_notes c
            WHERE c.against_statement_id = NEW.against_statement_id;
        IF carried + NEW.total_paise > invoice.total_paise THEN
            {_raise("credit notes never exceed their invoice")}
        END IF;
        PERFORM public.billing_number_from_counter(NEW.credit_note_no, NEW.financial_year, 'CREDIT_NOTE');
        RETURN NEW;
    END $$"""

USAGE_IN_ISSUE = f"""
    CREATE OR REPLACE FUNCTION public.statement_usage_in_issue() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM public.statements s WHERE s.id = NEW.statement_id
                       AND s.issue_xact = {XACT}) THEN
            {_raise("a statement takes lines and usage only in the transaction that issues it")}
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.usage_events u JOIN public.statements s ON s.id = NEW.statement_id
                       WHERE u.id = NEW.usage_event_id AND u.lab_member_id = s.lab_member_id) THEN
            {_raise("a statement''s usage belongs to its lab")}
        END IF;
        IF NEW.credit_note_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.credit_notes c WHERE c.id = NEW.credit_note_id AND c.issue_xact = {XACT}) THEN
            {_raise("a statement takes lines and usage only in the transaction that issues it")}
        END IF;
        IF NEW.credit_note_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.credit_notes c JOIN public.statements s ON s.id = NEW.statement_id
                WHERE c.id = NEW.credit_note_id AND c.lab_member_id = s.lab_member_id) THEN
            {_raise("a statement''s usage belongs to its lab")}
        END IF;
        RETURN NEW;
    END $$"""

COUNTERS_START = f"""
    CREATE OR REPLACE FUNCTION public.document_counters_start() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF NEW.next_no <> 1 THEN
            {_raise("a document counter starts at 1")}
        END IF;
        IF EXISTS (SELECT 1 FROM public.document_counters c WHERE c.series = NEW.series AND c.kind <> NEW.kind) THEN
            {_raise("a document series keeps one kind (invoices or credit notes)")}
        END IF;
        RETURN NEW;
    END $$"""

COUNTER_MOVED = f"""
    CREATE OR REPLACE FUNCTION public.document_counters_moved_with_document() RETURNS trigger LANGUAGE plpgsql
    {SEARCH_PATH} AS $$
    DECLARE
        number text;
    BEGIN
        IF {IS_OWNER} THEN
            RETURN NULL;
        END IF;
        number := {_number("NEW.next_no - 1")};
        IF NOT EXISTS (SELECT 1 FROM public.statements s WHERE s.invoice_no = number AND s.issue_xact = {XACT})
                AND NOT EXISTS (SELECT 1 FROM public.credit_notes c WHERE c.credit_note_no = number
                                AND c.issue_xact = {XACT}) THEN
            {_raise("a document counter moves only with its document (inserted in the same transaction)")}
        END IF;
        RETURN NULL;
    END $$"""

PAYMENTS_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.payments_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    DECLARE
        earlier integer;
        live integer;
        original record;
    BEGIN
        IF NEW.kind = 'PAYMENT' THEN
            SELECT count(*), count(*) FILTER (WHERE NOT EXISTS (
                       SELECT 1 FROM public.payments r WHERE r.reverses_payment_id = p.id))
                INTO earlier, live
                FROM public.payments p WHERE p.kind = 'PAYMENT' AND p.provider = NEW.provider
                    AND p.lab_member_id = NEW.lab_member_id AND p.method = NEW.method
                    AND p.provider_ref = NEW.provider_ref;
            IF live > 0 THEN
                {_raise("a reference is used again only after its earlier payments were reversed")}
            END IF;
            NEW.occurrence := earlier + 1;
        ELSE
            SELECT p.kind, p.lab_member_id, p.amount_paise, p.method, p.provider, p.provider_ref, p.occurrence
                INTO original FROM public.payments p WHERE p.id = NEW.reverses_payment_id;
            IF original.kind IS DISTINCT FROM 'PAYMENT' THEN
                {_raise("only a payment can be reversed")}
            END IF;
            IF original.lab_member_id <> NEW.lab_member_id OR original.amount_paise <> NEW.amount_paise
                    OR original.method <> NEW.method OR original.provider <> NEW.provider
                    OR original.provider_ref <> NEW.provider_ref THEN
                {_raise("a reversal repeats its payment (same lab, amount, method, provider and reference)")}
            END IF;
            NEW.occurrence := original.occurrence;
        END IF;
        RETURN NEW;
    END $$"""

BILLING_START = f"""
    CREATE OR REPLACE FUNCTION public.lab_billing_start(lab uuid) RETURNS date LANGUAGE sql STABLE {SEARCH_PATH}
    AS $$
        SELECT public.india_month(coalesce(
            (SELECT min(a.occurred_at) FROM public.audit_events a
                WHERE a.subject_type = 'member' AND a.subject_id = lab::text
                AND a.action = 'member.verification_decided' AND a.detail ->> 'decision' = 'APPROVE'),
            pg_catalog.now()))
    $$"""

VERIFIED_AT = f"""
    CREATE OR REPLACE FUNCTION public.members_verified_at_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF NEW.verified_at IS DISTINCT FROM OLD.verified_at AND NOT ({IS_OWNER}) AND (NEW.verified_at IS NULL
                OR NEW.verified_at < pg_catalog.clock_timestamp() - interval '5 minutes'
                OR NEW.verified_at > pg_catalog.clock_timestamp() + interval '5 minutes') THEN
            {_raise("verified_at is set only to the present (a decision''s own time): never moved or cleared")}
        END IF;
        RETURN NEW;
    END $$"""

ABHA_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.abha_publications_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM public.order_reports r WHERE r.id = NEW.root_report_id
                       AND r.order_id = NEW.order_id AND r.lab_member_id = NEW.lab_member_id
                       AND r.kind = 'ORIGINAL') THEN
            {_raise("an ABHA publication names the root report of its order and lab")}
        END IF;
        IF (SELECT g.decision::text FROM public.abha_agreements g WHERE g.order_id = NEW.order_id
            ORDER BY g.seq DESC LIMIT 1) IS DISTINCT FROM 'AGREED' THEN
            {_raise("an ABHA publication needs the patient''s yes (the order''s latest ABHA answer)")}
        END IF;
        IF EXISTS (SELECT 1 FROM public.order_reports r WHERE r.id = NEW.root_report_id AND r.withdrawn_at IS NOT NULL)
                OR NOT EXISTS (SELECT 1 FROM public.order_reports r WHERE r.order_id = NEW.order_id
                               AND r.superseded_at IS NULL AND r.withdrawn_at IS NULL) THEN
            {_raise("an ABHA publication needs a released report (current, never withdrawn)")}
        END IF;
        RETURN NEW;
    END $$"""

WEBHOOK_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.webhook_deliveries_replay_legal() RETURNS trigger LANGUAGE plpgsql
    {SEARCH_PATH} AS $$
    BEGIN
        IF OLD.status = 'DELIVERED' AND NEW.status IS DISTINCT FROM 'DELIVERED' THEN
            {_raise("a DELIVERED delivery is final")}
        END IF;
        IF OLD.status = 'FAILED' AND NEW.status = 'DELIVERED' THEN
            {_raise("a FAILED delivery is never marked delivered")}
        END IF;
        IF NEW.replay_count < OLD.replay_count OR NEW.replay_count > OLD.replay_count + 1 THEN
            {_raise("a replay count only goes up by one")}
        END IF;
        IF (NEW.replay_count = OLD.replay_count + 1)
                IS DISTINCT FROM (OLD.status = 'FAILED' AND NEW.status = 'PENDING') THEN
            {_raise("a FAILED delivery goes back to PENDING only by a replay, and a replay only from FAILED")}
        END IF;
        IF NEW.attempts < OLD.attempts AND NOT (NEW.attempts = 0 AND NEW.replay_count = OLD.replay_count + 1) THEN
            {_raise("attempts only go down with a replay")}
        END IF;
        IF NOT ({IS_OWNER}) THEN
            IF OLD.status = 'DELIVERED' AND NEW.delivered_at IS DISTINCT FROM OLD.delivered_at THEN
                {_raise("a DELIVERED delivery keeps its delivery time")}
            END IF;
            IF OLD.status = 'PENDING' AND NEW.status = 'FAILED' AND NOT (NEW.attempts >= 1
                    AND NEW.attempts = OLD.attempts
                    AND (NEW.last_error IS NOT NULL OR NEW.last_status_code IS NOT NULL)) THEN
                {_raise("a delivery fails only after a failed attempt (one at least, its outcome recorded)")}
            END IF;
        END IF;
        RETURN NEW;
    END $$"""

# ---------------------------------------------------------------------------------------------- functions as of 0054
NUMBER_FROM_COUNTER_0054 = f"""
    CREATE OR REPLACE FUNCTION public.billing_number_from_counter(no text, fy text) RETURNS void LANGUAGE plpgsql
    {SEARCH_PATH} AS $$
    DECLARE
        parts text[];
    BEGIN
        parts := pg_catalog.regexp_match(no, '^([A-Z]{{1,4}})/([0-9]{{4}})/([0-9]{{5,}})$');
        IF parts IS NULL OR parts[2] <> pg_catalog.substr(fy, 3, 2) || pg_catalog.substr(fy, 6, 2)
                OR NOT EXISTS (SELECT 1 FROM public.document_counters c WHERE c.series = parts[1]
                               AND c.financial_year = fy AND c.next_no = parts[3]::integer + 1) THEN
            {_raise("a document number comes from its counter")}
        END IF;
    END $$"""
STATEMENTS_LEGAL_0054 = f"""
    CREATE OR REPLACE FUNCTION public.statements_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    BEGIN
        NEW.issue_xact := {XACT};
        IF NEW.invoice_no IS NOT NULL THEN
            PERFORM public.billing_number_from_counter(NEW.invoice_no, NEW.financial_year);
        END IF;
        RETURN NEW;
    END $$"""
CREDIT_NOTES_LEGAL_0054 = CREDIT_NOTES_LEGAL.replace(
    "public.billing_number_from_counter(NEW.credit_note_no, NEW.financial_year, 'CREDIT_NOTE')",
    "public.billing_number_from_counter(NEW.credit_note_no, NEW.financial_year)")
USAGE_IN_ISSUE_0054 = f"""
    CREATE OR REPLACE FUNCTION public.statement_usage_in_issue() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM public.statements s WHERE s.id = NEW.statement_id
                       AND s.issue_xact = {XACT}) THEN
            {_raise("a statement takes lines and usage only in the transaction that issues it")}
        END IF;
        IF NEW.credit_note_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.credit_notes c WHERE c.id = NEW.credit_note_id AND c.issue_xact = {XACT}) THEN
            {_raise("a statement takes lines and usage only in the transaction that issues it")}
        END IF;
        RETURN NEW;
    END $$"""
COUNTERS_START_0054 = f"""
    CREATE OR REPLACE FUNCTION public.document_counters_start() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF NEW.next_no <> 1 THEN
            {_raise("a document counter starts at 1")}
        END IF;
        RETURN NEW;
    END $$"""
PAYMENTS_LEGAL_0054 = PAYMENTS_LEGAL.replace(
    "\n                    AND p.lab_member_id = NEW.lab_member_id AND p.method = NEW.method", "")
BILLING_START_0054 = BILLING_START.replace(
    "AND a.detail ->> 'decision' = 'APPROVE'),\n            pg_catalog.now()))",
    "AND a.detail ->> 'decision' = 'APPROVE'),\n            (SELECT m.verified_at FROM public.members m WHERE m.id = lab "
    "AND m.verification_status = 'APPROVED'),\n            pg_catalog.now()))")
ABHA_LEGAL_0054 = f"""
    CREATE OR REPLACE FUNCTION public.abha_publications_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM public.order_reports r WHERE r.id = NEW.root_report_id
                       AND r.order_id = NEW.order_id AND r.lab_member_id = NEW.lab_member_id
                       AND r.kind = 'ORIGINAL') THEN
            {_raise("an ABHA publication names the root report of its order and lab")}
        END IF;
        RETURN NEW;
    END $$"""
WEBHOOK_LEGAL_0054 = WEBHOOK_LEGAL[:WEBHOOK_LEGAL.index("        IF NOT (" + IS_OWNER)] + "        RETURN NEW;\n    END $$"

for _old, _new in ((CREDIT_NOTES_LEGAL, CREDIT_NOTES_LEGAL_0054), (PAYMENTS_LEGAL, PAYMENTS_LEGAL_0054),
                   (BILLING_START, BILLING_START_0054), (WEBHOOK_LEGAL, WEBHOOK_LEGAL_0054)):
    assert _old != _new, "a 0054 body was not derived"

_PRIVATE = ("billing_issue_marks", "billing_issue_policy")
_DEFINERS = ("billing_mark_issue(uuid, date)", "billing_issue_marked(uuid, date)", "billing_month_rules(uuid, date)")


def upgrade() -> None:
    # ---- L-3 / data M-7: the round-off line of a credit note
    op.add_column("credit_notes", sa.Column("round_off_paise", sa.Integer(), nullable=False,
                                            server_default=sa.text("0")))
    op.create_check_constraint("ck_credit_notes_round_off", "credit_notes", "round_off_paise BETWEEN 0 AND 99")
    op.drop_constraint("ck_credit_notes_total", "credit_notes")
    op.create_check_constraint("ck_credit_notes_total", "credit_notes",
                               "total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise + round_off_paise")

    # ---- L-4: each counter has a kind; numbers from their own kind; a counter moves only with its document
    op.add_column("document_counters", sa.Column("kind", sa.String(12), nullable=True))
    # the gapless guard refuses every UPDATE that is not next_no + 1 — lifted for this backfill only (found by the live
    # migration of the dev database: the suite migrates an empty one)
    op.execute("ALTER TABLE document_counters DISABLE TRIGGER trg_document_counters_gapless")
    op.execute("UPDATE document_counters d SET kind = CASE "
               "WHEN EXISTS (SELECT 1 FROM credit_notes c WHERE c.credit_note_no LIKE d.series || '/%') THEN 'CREDIT_NOTE' "
               "WHEN EXISTS (SELECT 1 FROM statements s WHERE s.invoice_no LIKE d.series || '/%') THEN 'INVOICE' "
               "WHEN d.series = 'NWC' THEN 'CREDIT_NOTE' ELSE 'INVOICE' END")
    op.execute("ALTER TABLE document_counters ENABLE TRIGGER trg_document_counters_gapless")
    op.alter_column("document_counters", "kind", nullable=False)
    op.create_check_constraint("ck_document_counters_kind", "document_counters", "kind IN ('INVOICE', 'CREDIT_NOTE')")
    op.execute(NUMBER_FROM_COUNTER)
    op.execute(COUNTERS_START)
    op.execute(COUNTER_MOVED)
    op.execute("CREATE CONSTRAINT TRIGGER trg_document_counters_moved AFTER UPDATE ON document_counters "
               "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.document_counters_moved_with_document()")

    # ---- L-5: statements only from the issue path
    op.create_table(
        "billing_issue_marks",
        sa.Column("xact", sa.BigInteger(), primary_key=True),
        sa.Column("lab_member_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("billing_month", sa.Date(), primary_key=True),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
    )
    op.create_table(
        "billing_issue_policy",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("future_months_allowed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    for table in _PRIVATE:
        op.execute(f"REVOKE ALL ON {table} FROM network_app")
    op.execute(LOCK_HELD)
    op.execute(MONTH_RULES)
    op.execute(MARK_ISSUE)
    op.execute(ISSUE_MARKED)
    for function in _DEFINERS:
        op.execute(f"REVOKE ALL ON FUNCTION public.{function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{function} TO network_app")
    op.execute(STATEMENTS_LEGAL)
    op.execute(CREDIT_NOTES_LEGAL)
    op.execute(USAGE_IN_ISSUE)
    op.execute("DROP FUNCTION IF EXISTS public.billing_number_from_counter(text, text)")

    # ---- data M-2: references per (provider, lab, method)
    op.drop_index("uq_payments_ref", table_name="payments")
    op.create_index("uq_payments_ref", "payments", ["provider", "lab_member_id", "method", "provider_ref", "occurrence"],
                    unique=True, postgresql_where=sa.text("kind = 'PAYMENT'"))
    op.execute(PAYMENTS_LEGAL)

    # ---- security M-1 (NB-028): billing starts only from the decision record; the record exists for every approved lab
    op.execute("ALTER TABLE audit_events DISABLE TRIGGER trg_audit_events_stamp_time")
    op.execute("""
        INSERT INTO audit_events (actor_type, actor_user_id, action, subject_type, subject_id, member_id, detail,
                                  occurred_at)
        SELECT 'SYSTEM', 'migration:0055', 'member.verification_decided', 'member', m.id::text, m.id,
               jsonb_build_object('decision', 'APPROVE', 'evidence_count', 0),
               coalesce(m.verified_at, a.created_at, clock_timestamp())
        FROM members m LEFT JOIN lab_billing_accounts a ON a.lab_member_id = m.id
        WHERE m.kind = 'LAB' AND m.verification_status = 'APPROVED' AND NOT EXISTS (
            SELECT 1 FROM audit_events e WHERE e.subject_type = 'member' AND e.subject_id = m.id::text
            AND e.action = 'member.verification_decided' AND e.detail ->> 'decision' = 'APPROVE')""")
    op.execute("ALTER TABLE audit_events ENABLE TRIGGER trg_audit_events_stamp_time")
    op.execute(BILLING_START)
    op.execute(VERIFIED_AT)
    op.execute("CREATE TRIGGER trg_members_verified_at_legal BEFORE UPDATE OF verified_at ON members FOR EACH ROW "
               "EXECUTE FUNCTION public.members_verified_at_legal()")

    # ---- security M-3 / M-4
    op.execute(ABHA_LEGAL)
    op.execute(WEBHOOK_LEGAL)

    # ---- spec M-5: TDS deducted, certificate awaited
    op.create_table(
        "tds_awaited",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("lab_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("financial_year", sa.String(7), nullable=False),
        sa.Column("quarter", sa.SmallInteger(), nullable=False),
        sa.Column("recorded_by_actor_type", sa.String(16), nullable=False),
        sa.Column("recorded_by", sa.String(128), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.CheckConstraint("amount_paise > 0", name="ck_tds_awaited_amount"),
        sa.CheckConstraint("quarter BETWEEN 1 AND 4", name="ck_tds_awaited_quarter"),
        sa.CheckConstraint("financial_year ~ '^[0-9]{4}-[0-9]{2}$'", name="ck_tds_awaited_fy"),
    )
    op.create_index("ix_tds_awaited_lab", "tds_awaited", ["lab_member_id", "recorded_at"])
    op.execute("CREATE TRIGGER trg_tds_awaited_lab_only BEFORE INSERT OR UPDATE OF lab_member_id ON tds_awaited "
               "FOR EACH ROW EXECUTE FUNCTION public.billing_lab_only()")
    op.execute("CREATE TRIGGER trg_tds_awaited_append_only BEFORE UPDATE OR DELETE ON tds_awaited "
               "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON tds_awaited FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("tds_awaited")
    op.execute(WEBHOOK_LEGAL_0054)
    op.execute(ABHA_LEGAL_0054)
    op.execute("DROP TRIGGER IF EXISTS trg_members_verified_at_legal ON members")
    op.execute("DROP FUNCTION IF EXISTS public.members_verified_at_legal()")
    op.execute(BILLING_START_0054)        # the backfilled decision records stay (append-only audit; harmless)
    op.execute(PAYMENTS_LEGAL_0054)
    op.drop_index("uq_payments_ref", table_name="payments")
    op.create_index("uq_payments_ref", "payments", ["provider", "provider_ref", "occurrence"], unique=True,
                    postgresql_where=sa.text("kind = 'PAYMENT'"))
    op.execute(NUMBER_FROM_COUNTER_0054)
    op.execute(USAGE_IN_ISSUE_0054)
    op.execute(CREDIT_NOTES_LEGAL_0054)
    op.execute(STATEMENTS_LEGAL_0054)
    for function in ("billing_number_from_counter(text, text, text)", *_DEFINERS, "billing_lock_held()"):
        op.execute(f"DROP FUNCTION IF EXISTS public.{function}")
    for table in _PRIVATE:
        op.drop_table(table)
    op.execute("DROP TRIGGER IF EXISTS trg_document_counters_moved ON document_counters")
    op.execute("DROP FUNCTION IF EXISTS public.document_counters_moved_with_document()")
    op.execute(COUNTERS_START_0054)
    op.drop_constraint("ck_document_counters_kind", "document_counters")
    op.drop_column("document_counters", "kind")
    op.drop_constraint("ck_credit_notes_total", "credit_notes")
    op.create_check_constraint("ck_credit_notes_total", "credit_notes",
                               "total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise")
    op.drop_constraint("ck_credit_notes_round_off", "credit_notes")
    op.drop_column("credit_notes", "round_off_paise")
