"""Plan 07 review round 1 (fix list K-1..K-10; DONT-DO #53 for INSERT-shaped rewrites).

★ K-4 — money documents cannot be rewritten by INSERTING rows (each refusal names its rule; tested as the service role):
  - ``statements`` / ``credit_notes`` carry ``issue_xact`` (the top-level transaction id, stamped by a trigger);
    ``statement_lines`` and ``statement_usage`` are accepted only in the transaction that inserted their statement
    (and credit note);
  - a credit note belongs to its invoice's lab, needs a money-due invoice, and all credit notes of an invoice never
    exceed it (checked under the billing lock);
  - a document counter starts at 1; an invoice or credit-note number is the one its counter just issued
    (``next_no = number + 1``, same series and financial year);
  - a payment REVERSAL repeats its payment (lab, amount, method, provider, reference) and only a PAYMENT is reversed;
  - a ledger reversal names a completion of the same order and lab;
  - a billing account belongs to an APPROVED lab and never starts before ``lab_billing_start(lab)``: the India month of
    the lab's FIRST approval decision (the audit record), else of ``verified_at`` while APPROVED (labs approved by owner
    SQL), else now (K-8).
★ K-7 — ``payments.occurrence``: a reference may be used again only after every earlier payment with it was REVERSED (a
  re-presented cheque); the unique index is per (provider, reference, occurrence); the trigger computes the occurrence.
★ K-6 — ``abha_publications``: plan 06's own fact (one row per report chain, the ROOT report), written in the ABHA
  module with no billing import and no billing lock; the billing sweep turns it into REPORT_PUBLISHED_TO_ABHA.
★ Owner ruling (TDS, accountant Q-A9): payment method TDS_DEDUCTED.
★ Security M-1 — ``webhook_deliveries``: UPDATE only on the columns the code writes; DELIVERED is final; FAILED never
  becomes DELIVERED; ``attempts`` only goes down (to 0) together with a replay.

Revision ID: 0054_money_round1
Revises: 0053_webhook_replay
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0054_money_round1"
down_revision = "0053_webhook_replay"
branch_labels = None
depends_on = None

#: FROZEN copy of app.billing.models.BILLING_LOCK (tests/test_billing_schema.py compares 0052's copy with it).
BILLING_LOCK = 0x4F4E424C
SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
XACT = "pg_catalog.pg_current_xact_id()::text::bigint"
WEBHOOK_UPDATE_COLUMNS = ("status", "attempts", "available_at", "leased_until", "last_status_code", "last_error",
                          "last_attempt_at", "delivered_at", "replay_count")

USAGE_BEFORE_INSERT_0052 = f"""
    CREATE OR REPLACE FUNCTION public.usage_events_before_insert() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    DECLARE
        last_billed date;
    BEGIN
        PERFORM pg_catalog.pg_advisory_xact_lock_shared({BILLING_LOCK});
        NEW.recorded_at := pg_catalog.clock_timestamp();
        NEW.billing_month := public.india_month(NEW.occurred_at);
        NEW.late := false;
        SELECT max(s.billing_month) INTO last_billed FROM public.statements s
            WHERE s.lab_member_id = NEW.lab_member_id;
        IF last_billed IS NOT NULL AND NEW.billing_month <= last_billed THEN
            NEW.billing_month := (last_billed + interval '1 month')::date;
            NEW.late := true;
        END IF;
        RETURN NEW;
    END $$"""

WEBHOOK_REPLAY_0053 = f"""
    CREATE OR REPLACE FUNCTION public.webhook_deliveries_replay_legal() RETURNS trigger LANGUAGE plpgsql
    {SEARCH_PATH} AS $$
    BEGIN
        IF NEW.replay_count < OLD.replay_count OR NEW.replay_count > OLD.replay_count + 1 THEN
            RAISE EXCEPTION 'a replay count only goes up by one' USING ERRCODE = 'check_violation';
        END IF;
        IF (NEW.replay_count = OLD.replay_count + 1)
                IS DISTINCT FROM (OLD.status = 'FAILED' AND NEW.status = 'PENDING') THEN
            RAISE EXCEPTION 'a FAILED delivery goes back to PENDING only by a replay, and a replay only from FAILED'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def _raise(message: str) -> str:
    return f"RAISE EXCEPTION '{message}' USING ERRCODE = 'check_violation';"


def upgrade() -> None:
    op.execute("ALTER TYPE payment_method ADD VALUE IF NOT EXISTS 'TDS_DEDUCTED'")

    # ---- K-4: lines and usage links only in the issuing transaction
    op.add_column("statements", sa.Column("issue_xact", sa.BigInteger(), nullable=True))
    op.add_column("credit_notes", sa.Column("issue_xact", sa.BigInteger(), nullable=True))
    op.execute(f"""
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
        END $$""")
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.statements_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
        BEGIN
            NEW.issue_xact := {XACT};
            IF NEW.invoice_no IS NOT NULL THEN
                PERFORM public.billing_number_from_counter(NEW.invoice_no, NEW.financial_year);
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_statements_legal BEFORE INSERT ON statements FOR EACH ROW "
               "EXECUTE FUNCTION public.statements_legal()")
    op.execute(f"""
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
            PERFORM public.billing_number_from_counter(NEW.credit_note_no, NEW.financial_year);
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_credit_notes_legal BEFORE INSERT ON credit_notes FOR EACH ROW "
               "EXECUTE FUNCTION public.credit_notes_legal()")
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.statement_lines_in_issue() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
        AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM public.statements s WHERE s.id = NEW.statement_id
                           AND s.issue_xact = {XACT}) THEN
                {_raise("a statement takes lines and usage only in the transaction that issues it")}
            END IF;
            RETURN NEW;
        END $$""")
    op.execute(f"""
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
        END $$""")
    for table in ("statement_lines", "statement_usage"):
        op.execute(f"CREATE TRIGGER trg_{table}_in_issue BEFORE INSERT ON {table} FOR EACH ROW "
                   f"EXECUTE FUNCTION public.{table}_in_issue()")

    # ---- K-4: counters start at 1
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.document_counters_start() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
        AS $$
        BEGIN
            IF NEW.next_no <> 1 THEN
                {_raise("a document counter starts at 1")}
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_document_counters_start BEFORE INSERT ON document_counters FOR EACH ROW "
               "EXECUTE FUNCTION public.document_counters_start()")

    # ---- K-4 + K-7: payments
    op.add_column("payments", sa.Column("occurrence", sa.SmallInteger(), nullable=False, server_default=sa.text("1")))
    op.create_check_constraint("ck_payments_occurrence", "payments", "occurrence >= 1")
    op.drop_index("uq_payments_ref", table_name="payments")
    op.create_index("uq_payments_ref", "payments", ["provider", "provider_ref", "occurrence"], unique=True,
                    postgresql_where=sa.text("kind = 'PAYMENT'"))
    op.execute(f"""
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
        END $$""")
    op.execute("CREATE TRIGGER trg_payments_legal BEFORE INSERT ON payments FOR EACH ROW "
               "EXECUTE FUNCTION public.payments_legal()")

    # ---- K-4: a ledger reversal names a completion of the same order and lab (the shared lock stays first)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.usage_events_before_insert() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
        AS $$
        DECLARE
            last_billed date;
        BEGIN
            PERFORM pg_catalog.pg_advisory_xact_lock_shared({BILLING_LOCK});
            IF NEW.usage_type = 'ORDER_COMPLETED_REVERSED' AND NEW.reverses_id IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM public.usage_events o WHERE o.id = NEW.reverses_id
                    AND o.usage_type = 'ORDER_COMPLETED' AND o.order_id = NEW.order_id
                    AND o.lab_member_id = NEW.lab_member_id) THEN
                {_raise("a ledger reversal names a completion of the same order and lab")}
            END IF;
            NEW.recorded_at := pg_catalog.clock_timestamp();
            NEW.billing_month := public.india_month(NEW.occurred_at);
            NEW.late := false;
            SELECT max(s.billing_month) INTO last_billed FROM public.statements s
                WHERE s.lab_member_id = NEW.lab_member_id;
            IF last_billed IS NOT NULL AND NEW.billing_month <= last_billed THEN
                NEW.billing_month := (last_billed + interval '1 month')::date;
                NEW.late := true;
            END IF;
            RETURN NEW;
        END $$""")

    # ---- K-8 + K-4: when billing starts, and accounts only for approved labs, never back-dated
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.lab_billing_start(lab uuid) RETURNS date LANGUAGE sql STABLE {SEARCH_PATH}
        AS $$
            SELECT public.india_month(coalesce(
                (SELECT min(a.occurred_at) FROM public.audit_events a
                    WHERE a.subject_type = 'member' AND a.subject_id = lab::text
                    AND a.action = 'member.verification_decided' AND a.detail ->> 'decision' = 'APPROVE'),
                (SELECT m.verified_at FROM public.members m WHERE m.id = lab AND m.verification_status = 'APPROVED'),
                pg_catalog.now()))
        $$""")
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.lab_billing_accounts_start() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
        AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM public.members m WHERE m.id = NEW.lab_member_id
                           AND m.verification_status = 'APPROVED') THEN
                {_raise("only an approved lab has a billing account")}
            END IF;
            IF NEW.billing_start_month < public.lab_billing_start(NEW.lab_member_id) THEN
                {_raise("a billing account starts no earlier than the lab''s approval month")}
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_lab_billing_accounts_start BEFORE INSERT ON lab_billing_accounts FOR EACH ROW "
               "EXECUTE FUNCTION public.lab_billing_accounts_start()")

    # ---- K-6: plan 06's own publication fact
    op.create_table(
        "abha_publications",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False, unique=True),
        sa.Column("order_id", UUID(as_uuid=True), sa.ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("root_report_id", UUID(as_uuid=True), sa.ForeignKey("order_reports.id", ondelete="RESTRICT"),
                  nullable=False, unique=True),
        sa.Column("lab_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.abha_publications_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
        AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM public.order_reports r WHERE r.id = NEW.root_report_id
                           AND r.order_id = NEW.order_id AND r.lab_member_id = NEW.lab_member_id
                           AND r.kind = 'ORIGINAL') THEN
                {_raise("an ABHA publication names the root report of its order and lab")}
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_abha_publications_legal BEFORE INSERT ON abha_publications FOR EACH ROW "
               "EXECUTE FUNCTION public.abha_publications_legal()")
    op.execute("CREATE TRIGGER trg_abha_publications_append_only BEFORE UPDATE OR DELETE ON abha_publications "
               "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON abha_publications FROM network_app")

    # ---- security M-1: webhook deliveries
    op.execute("REVOKE UPDATE ON webhook_deliveries FROM network_app")
    op.execute(f"GRANT UPDATE ({', '.join(WEBHOOK_UPDATE_COLUMNS)}) ON webhook_deliveries TO network_app")
    op.execute(f"""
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
            RETURN NEW;
        END $$""")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute(WEBHOOK_REPLAY_0053)
    op.execute(f"REVOKE UPDATE ({', '.join(WEBHOOK_UPDATE_COLUMNS)}) ON webhook_deliveries FROM network_app")
    op.execute("GRANT UPDATE ON webhook_deliveries TO network_app")
    op.drop_table("abha_publications")
    op.execute("DROP TRIGGER IF EXISTS trg_lab_billing_accounts_start ON lab_billing_accounts")
    op.execute(USAGE_BEFORE_INSERT_0052)
    op.execute("DROP TRIGGER IF EXISTS trg_payments_legal ON payments")
    op.drop_index("uq_payments_ref", table_name="payments")
    op.create_index("uq_payments_ref", "payments", ["provider", "provider_ref"], unique=True,
                    postgresql_where=sa.text("kind = 'PAYMENT'"))
    op.drop_constraint("ck_payments_occurrence", "payments")
    op.drop_column("payments", "occurrence")
    op.execute("DROP TRIGGER IF EXISTS trg_document_counters_start ON document_counters")
    for table in ("statement_lines", "statement_usage"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_in_issue ON {table}")
    op.execute("DROP TRIGGER IF EXISTS trg_credit_notes_legal ON credit_notes")
    op.execute("DROP TRIGGER IF EXISTS trg_statements_legal ON statements")
    op.drop_column("credit_notes", "issue_xact")
    op.drop_column("statements", "issue_xact")
    for function in ("abha_publications_legal()", "lab_billing_accounts_start()", "lab_billing_start(uuid)",
                     "payments_legal()", "document_counters_start()", "statement_lines_in_issue()",
                     "statement_usage_in_issue()",
                     "credit_notes_legal()", "statements_legal()", "billing_number_from_counter(text, text)"):
        op.execute(f"DROP FUNCTION IF EXISTS public.{function}")
    # The payment_method value TDS_DEDUCTED stays (PostgreSQL cannot drop an enum value); 0054's refusal keeps rows
    # that need it from a downgrade (app.migration_guard: TDS_DEDUCTED payments — added in review round 2, data M-1).
