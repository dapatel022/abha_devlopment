"""Plan 07: money — price lists, lab billing accounts, plan assignments, the usage ledger, statements and their lines,
credit notes, statement usage, document counters, payments and billing reminders (design §9; rulings P7-1..P7-27).

★ ``india_month(ts)`` — the India (Asia/Kolkata) month of a timestamp, whatever the session time zone.
★ ``usage_events_before_insert`` — sets ``recorded_at`` (clock_timestamp), ``billing_month`` and ``late``: a row whose
  month is already on that lab's statement ROLLS FORWARD to the first unbilled month, marked late (P7-11). It takes the
  billing advisory lock in SHARED mode, so a row can never be inserted while a statement for its lab is being issued
  (issuance holds the lock exclusively) — without it, a row committed during issuance would land in the issued month
  but on no statement.
★ ``billing_lab_only`` — every billing row with a ``lab_member_id`` belongs to a LAB (P7-22).
★ Append-only (``append_only_guard``) except ``lab_billing_accounts`` (UPDATE of ``gstin`` only; the trigger keeps the
  rest and bumps ``profile_version``) and ``document_counters`` (UPDATE of ``next_no`` only, by exactly +1: gapless).
★ Seed: price list v1 from ``app/billing/data/price-list-v1.json`` (₹0 everywhere, effective 2026-11-01; P7-1).

Revision ID: 0052_billing
Revises: 0051_family_round3
"""
import hashlib
import json
from datetime import date
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0052_billing"
down_revision = "0051_family_round3"
branch_labels = None
depends_on = None

#: FROZEN copy of app.billing.models.BILLING_LOCK (tests/test_billing_schema.py compares them).
BILLING_LOCK = 0x4F4E424C
SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
PRICE_LIST_V1 = Path(__file__).resolve().parents[2].joinpath("app", "billing", "data", "price-list-v1.json")


def _enum(name, *values):
    return postgresql.ENUM(*values, name=name, create_type=False)


lab_plan = _enum("lab_plan", "FREE", "STANDARD", "API")
usage_type = _enum("usage_type", "ORDER_COMPLETED", "ORDER_COMPLETED_REVERSED", "REPORT_PUBLISHED_TO_ABHA",
                   "API_ORDER_RECEIVED")
document_kind = _enum("billing_document_kind", "TAX_INVOICE", "INVOICE", "STATEMENT")
line_item = _enum("billing_line_item", "PLAN_MONTHLY", "ORDER_COMPLETED", "ORDER_COMPLETED_NOT_BILLABLE",
                  "REPORT_PUBLISHED_TO_ABHA", "API_ORDER_RECEIVED")
credit_note_kind = _enum("credit_note_kind", "USAGE_REVERSAL", "WAIVER")
waiver_reason = _enum("billing_waiver_reason", "GOODWILL", "BILLING_ERROR", "DISPUTE_SETTLED", "OTHER")
payment_kind = _enum("payment_kind", "PAYMENT", "REVERSAL")
payment_method = _enum("payment_method", "BANK_TRANSFER", "UPI", "CHEQUE", "PROVIDER")
reversal_reason = _enum("payment_reversal_reason", "BOUNCED", "ENTERED_IN_ERROR", "REFUNDED")
reminder_kind = _enum("billing_reminder_kind", "STATEMENT_ISSUED", "OVERDUE", "PAST_GRACE")
reminder_outcome = _enum("billing_reminder_outcome", "QUEUED", "NO_CONTACT")
NEW_ENUMS = (lab_plan, usage_type, document_kind, line_item, credit_note_kind, waiver_reason, payment_kind,
             payment_method, reversal_reason, reminder_kind, reminder_outcome)
NEW_TEMPLATES = ("BILLING_STATEMENT_ISSUED", "BILLING_OVERDUE", "BILLING_PAST_GRACE")

TABLES = ("billing_price_lists", "lab_billing_accounts", "lab_plan_assignments", "usage_events", "statements",
          "statement_lines", "credit_notes", "statement_usage", "document_counters", "payments", "billing_reminders")
APPEND_ONLY = tuple(t for t in TABLES if t not in ("lab_billing_accounts", "document_counters"))
LAB_TABLES = ("lab_billing_accounts", "lab_plan_assignments", "usage_events", "statements", "credit_notes", "payments")

_ID = {"primary_key": True, "server_default": sa.text("gen_random_uuid()")}
_TAX_TOTAL = "total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise"
_TAX_NON_NEGATIVE = ("taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0 AND "
                     "cgst_rate_bp >= 0 AND sgst_rate_bp >= 0 AND igst_rate_bp >= 0")
_GSTIN = "'^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'"


def _fk(name, table, nullable=False):
    return sa.Column(name, UUID(as_uuid=True), sa.ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=nullable)


def _lab():
    return _fk("lab_member_id", "members")


def _clock(name):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()"))


def _paise(name):
    return sa.Column(name, sa.BigInteger(), nullable=False)


def _actor(prefix):
    return [sa.Column(f"{prefix}_actor_type", sa.String(16), nullable=False),
            sa.Column(prefix, sa.String(128), nullable=False)]


def _tax_columns():
    return [_paise("taxable_paise"), sa.Column("cgst_rate_bp", sa.Integer(), nullable=False), _paise("cgst_paise"),
            sa.Column("sgst_rate_bp", sa.Integer(), nullable=False), _paise("sgst_paise"),
            sa.Column("igst_rate_bp", sa.Integer(), nullable=False), _paise("igst_paise"), _paise("total_paise")]


def _month_check(column, table):
    return sa.CheckConstraint(f"EXTRACT(DAY FROM {column}) = 1", name=f"ck_{table}_month")


def content_sha256(data: dict) -> str:
    """The canonical hash of a price list's content: the same rule as ``app.billing.prices.content_sha256`` (a test
    compares the two on the v1 file)."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def upgrade() -> None:
    bind = op.get_bind()
    for enum in NEW_ENUMS:
        enum.create(bind, checkfirst=True)
    for value in NEW_TEMPLATES:
        op.execute(f"ALTER TYPE message_template ADD VALUE IF NOT EXISTS '{value}'")

    op.execute("CREATE OR REPLACE FUNCTION public.india_month(ts timestamptz) RETURNS date LANGUAGE sql STABLE "
               f"{SEARCH_PATH} AS $$ SELECT date_trunc('month', ts AT TIME ZONE 'Asia/Kolkata')::date $$")

    op.create_table(
        "billing_price_lists",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        sa.Column("version", sa.Integer(), nullable=False, unique=True),
        sa.Column("effective_from", sa.Date(), nullable=False),
        _paise("standard_monthly_paise"), _paise("api_monthly_paise"), _paise("order_completed_paise"),
        _paise("abha_report_paise"), _paise("api_order_paise"),
        sa.Column("per_order_fee_enabled", sa.Boolean(), nullable=False),
        sa.Column("gst_rate_bp", sa.Integer(), nullable=False),
        sa.Column("sac_code", sa.String(8), nullable=False),
        sa.Column("source_note", sa.String(200), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        *_actor("loaded_by"),
        _clock("loaded_at"),
        _month_check("effective_from", "billing_price_lists"),
        sa.CheckConstraint("version > 0", name="ck_billing_price_lists_version"),
        sa.CheckConstraint("standard_monthly_paise >= 0 AND api_monthly_paise >= 0 AND order_completed_paise >= 0 "
                           "AND abha_report_paise >= 0 AND api_order_paise >= 0", name="ck_billing_price_lists_paise"),
        sa.CheckConstraint("per_order_fee_enabled OR order_completed_paise = 0",
                           name="ck_billing_price_lists_fee_lock"),
        sa.CheckConstraint("abha_report_paise = 0 AND api_order_paise = 0", name="ck_billing_price_lists_count_only"),
        sa.CheckConstraint("gst_rate_bp BETWEEN 0 AND 2800", name="ck_billing_price_lists_gst_rate"),
        sa.CheckConstraint("sac_code ~ '^[0-9]{6}$'", name="ck_billing_price_lists_sac"),
        sa.CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_billing_price_lists_sha"),
    )

    op.create_table(
        "lab_billing_accounts",
        sa.Column("lab_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("gstin", sa.String(15), nullable=True),
        sa.Column("billing_start_month", sa.Date(), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        _clock("created_at"), _clock("updated_at"),
        sa.CheckConstraint(f"gstin IS NULL OR gstin ~ {_GSTIN}", name="ck_lab_billing_accounts_gstin"),
        _month_check("billing_start_month", "lab_billing_accounts"),
    )

    op.create_table(
        "lab_plan_assignments",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False, unique=True),
        _lab(),
        sa.Column("plan", lab_plan, nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("trial_until", sa.Date(), nullable=True),
        sa.Column("reason", sa.String(200), nullable=False),
        *_actor("assigned_by"),
        _clock("created_at"),
        _month_check("effective_from", "lab_plan_assignments"),
        sa.CheckConstraint("trial_until IS NULL OR (EXTRACT(DAY FROM trial_until) = 1 AND "
                           "trial_until >= effective_from)", name="ck_lab_plan_assignments_trial"),
    )
    op.create_index("ix_lab_plan_assignments_lab", "lab_plan_assignments", ["lab_member_id", "effective_from"])

    op.create_table(
        "usage_events",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False, unique=True),
        _lab(),
        sa.Column("usage_type", usage_type, nullable=False),
        _fk("order_id", "orders"),
        _fk("send_id", "order_sends", nullable=True),
        _fk("report_id", "order_reports", nullable=True),
        _fk("reverses_id", "usage_events", nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        _clock("recorded_at"),
        sa.Column("billing_month", sa.Date(), nullable=False, server_default=sa.text("'1970-01-01'")),
        sa.Column("late", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.CheckConstraint("(usage_type = 'ORDER_COMPLETED_REVERSED') = (reverses_id IS NOT NULL)",
                           name="ck_usage_events_reversal"),
        sa.CheckConstraint("(usage_type = 'API_ORDER_RECEIVED') = (send_id IS NOT NULL)", name="ck_usage_events_send"),
        sa.CheckConstraint("(usage_type = 'REPORT_PUBLISHED_TO_ABHA') = (report_id IS NOT NULL)",
                           name="ck_usage_events_report"),
    )
    for name, column, kind in (("uq_usage_events_completed", "order_id", "ORDER_COMPLETED"),
                               ("uq_usage_events_reversed", "order_id", "ORDER_COMPLETED_REVERSED"),
                               ("uq_usage_events_send", "send_id", "API_ORDER_RECEIVED"),
                               ("uq_usage_events_report", "report_id", "REPORT_PUBLISHED_TO_ABHA")):
        op.create_index(name, "usage_events", [column], unique=True,
                        postgresql_where=sa.text(f"usage_type = '{kind}'"))
    op.create_index("ix_usage_events_lab_month", "usage_events", ["lab_member_id", "billing_month"])

    op.create_table(
        "statements",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _lab(),
        sa.Column("billing_month", sa.Date(), nullable=False),
        sa.Column("kind", document_kind, nullable=False),
        sa.Column("invoice_no", sa.String(16), nullable=True, unique=True),
        sa.Column("financial_year", sa.String(7), nullable=False),
        _clock("issued_at"),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=True),
        sa.Column("plan", lab_plan, nullable=False),
        sa.Column("trial", sa.Boolean(), nullable=False),
        sa.Column("price_list_version", sa.Integer(), nullable=False),
        sa.Column("supplier_name", sa.String(255), nullable=True),
        sa.Column("supplier_gstin", sa.String(15), nullable=True),
        sa.Column("supplier_state", sa.String(2), nullable=True),
        sa.Column("supplier_address", sa.String(600), nullable=True),
        sa.Column("recipient_name", sa.String(255), nullable=False),
        sa.Column("recipient_gstin", sa.String(15), nullable=True),
        sa.Column("recipient_state", sa.String(2), nullable=True),
        sa.Column("recipient_address", sa.String(600), nullable=True),
        sa.Column("place_of_supply", sa.String(2), nullable=True),
        sa.Column("sac_code", sa.String(8), nullable=False),
        *_tax_columns(),
        *_actor("issued_by"),
        sa.UniqueConstraint("lab_member_id", "billing_month", name="uq_statements_lab_month"),
        _month_check("billing_month", "statements"),
        sa.CheckConstraint(_TAX_NON_NEGATIVE, name="ck_statements_non_negative"),
        sa.CheckConstraint(_TAX_TOTAL, name="ck_statements_total"),
        sa.CheckConstraint("(kind = 'STATEMENT') = (total_paise = 0)", name="ck_statements_kind_total"),
        sa.CheckConstraint("(kind = 'STATEMENT') = (invoice_no IS NULL) AND (kind = 'STATEMENT') = (due_on IS NULL)",
                           name="ck_statements_kind_number"),
        sa.CheckConstraint("kind <> 'TAX_INVOICE' OR supplier_gstin IS NOT NULL", name="ck_statements_tax_invoice"),
        sa.CheckConstraint("kind <> 'INVOICE' OR cgst_paise + sgst_paise + igst_paise = 0",
                           name="ck_statements_invoice"),
        sa.CheckConstraint("NOT (cgst_paise > 0 AND igst_paise > 0)", name="ck_statements_one_tax_kind"),
        sa.CheckConstraint("kind = 'STATEMENT' OR (supplier_name IS NOT NULL AND supplier_state IS NOT NULL "
                           "AND supplier_address IS NOT NULL)", name="ck_statements_supplier"),
        sa.CheckConstraint("due_on IS NULL OR due_on >= issued_on", name="ck_statements_due"),
        sa.CheckConstraint("financial_year ~ '^[0-9]{4}-[0-9]{2}$'", name="ck_statements_fy"),
    )

    op.create_table(
        "statement_lines",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("statement_id", "statements"),
        sa.Column("line_no", sa.SmallInteger(), nullable=False),
        sa.Column("item", line_item, nullable=False),
        sa.Column("description", sa.String(120), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        _paise("unit_paise"), _paise("amount_paise"),
        sa.UniqueConstraint("statement_id", "line_no", name="uq_statement_lines_no"),
        sa.CheckConstraint("quantity >= 0 AND unit_paise >= 0", name="ck_statement_lines_non_negative"),
        sa.CheckConstraint("amount_paise = quantity * unit_paise", name="ck_statement_lines_amount"),
    )

    op.create_table(
        "credit_notes",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        sa.Column("credit_note_no", sa.String(16), nullable=False, unique=True),
        sa.Column("financial_year", sa.String(7), nullable=False),
        _lab(),
        sa.Column("kind", credit_note_kind, nullable=False),
        _fk("against_statement_id", "statements"),
        _fk("issued_with_statement_id", "statements", nullable=True),
        sa.Column("waiver_reason", waiver_reason, nullable=True),
        sa.Column("place_of_supply", sa.String(2), nullable=True),
        *_tax_columns(),
        _clock("issued_at"),
        sa.Column("issued_on", sa.Date(), nullable=False),
        *_actor("issued_by"),
        sa.CheckConstraint(_TAX_NON_NEGATIVE, name="ck_credit_notes_non_negative"),
        sa.CheckConstraint(_TAX_TOTAL, name="ck_credit_notes_total"),
        sa.CheckConstraint("total_paise > 0", name="ck_credit_notes_positive"),
        sa.CheckConstraint("(kind = 'WAIVER') = (waiver_reason IS NOT NULL)", name="ck_credit_notes_waiver"),
        sa.CheckConstraint("(kind = 'USAGE_REVERSAL') = (issued_with_statement_id IS NOT NULL)",
                           name="ck_credit_notes_issued_with"),
        sa.CheckConstraint("NOT (cgst_paise > 0 AND igst_paise > 0)", name="ck_credit_notes_one_tax_kind"),
    )
    op.create_index("ix_credit_notes_against", "credit_notes", ["against_statement_id"])

    op.create_table(
        "statement_usage",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        sa.Column("usage_event_id", UUID(as_uuid=True), sa.ForeignKey("usage_events.id", ondelete="RESTRICT"),
                  nullable=False, unique=True),
        _fk("statement_id", "statements"),
        _paise("unit_paise"),
        _fk("credit_note_id", "credit_notes", nullable=True),
        sa.CheckConstraint("(unit_paise < 0) = (credit_note_id IS NOT NULL)", name="ck_statement_usage_credit"),
    )
    op.create_index("ix_statement_usage_statement", "statement_usage", ["statement_id"])

    op.create_table(
        "document_counters",
        sa.Column("series", sa.String(8), primary_key=True),
        sa.Column("financial_year", sa.String(7), primary_key=True),
        sa.Column("next_no", sa.Integer(), nullable=False),
        sa.CheckConstraint("next_no >= 1", name="ck_document_counters_next"),
    )

    op.create_table(
        "payments",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _lab(),
        sa.Column("kind", payment_kind, nullable=False),
        _paise("amount_paise"),
        sa.Column("method", payment_method, nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("provider_ref", sa.String(64), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        _fk("reverses_payment_id", "payments", nullable=True),
        sa.Column("reversal_reason", reversal_reason, nullable=True),
        *_actor("recorded_by"),
        _clock("recorded_at"),
        sa.CheckConstraint("amount_paise > 0", name="ck_payments_amount"),
        sa.CheckConstraint("provider_ref ~ '^[A-Za-z0-9/_.-]{1,64}$'", name="ck_payments_ref"),
        sa.CheckConstraint("(kind = 'REVERSAL') = (reverses_payment_id IS NOT NULL) AND "
                           "(kind = 'REVERSAL') = (reversal_reason IS NOT NULL)", name="ck_payments_reversal"),
    )
    op.create_index("uq_payments_ref", "payments", ["provider", "provider_ref"], unique=True,
                    postgresql_where=sa.text("kind = 'PAYMENT'"))
    op.create_index("uq_payments_reverses", "payments", ["reverses_payment_id"], unique=True,
                    postgresql_where=sa.text("kind = 'REVERSAL'"))
    op.create_index("ix_payments_lab", "payments", ["lab_member_id"])

    op.create_table(
        "billing_reminders",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("statement_id", "statements"),
        sa.Column("kind", reminder_kind, nullable=False),
        sa.Column("outcome", reminder_outcome, nullable=False),
        _fk("message_id", "outgoing_messages", nullable=True),
        _clock("created_at"),
        sa.UniqueConstraint("statement_id", "kind", name="uq_billing_reminders_kind"),
        sa.CheckConstraint("(outcome = 'QUEUED') = (message_id IS NOT NULL)", name="ck_billing_reminders_message"),
    )

    # ---- every lab_member_id is a LAB (P7-22)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.billing_lab_only() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM public.members m WHERE m.id = NEW.lab_member_id AND m.kind = 'LAB') THEN
                RAISE EXCEPTION 'billing rows belong to labs only (%)', TG_TABLE_NAME USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$""")
    for table in LAB_TABLES:
        op.execute(f"CREATE TRIGGER trg_{table}_lab_only BEFORE INSERT OR UPDATE OF lab_member_id ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION public.billing_lab_only()")

    # ---- the ledger's month, lateness and roll-forward (P7-11), serialised with issuance (shared lock)
    op.execute(f"""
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
        END $$""")
    op.execute("CREATE TRIGGER trg_usage_events_before_insert BEFORE INSERT ON usage_events "
               "FOR EACH ROW EXECUTE FUNCTION public.usage_events_before_insert()")

    # ---- the lab's account: only the GSTIN changes; every change bumps the version (DONT-DO #24, #53)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.lab_billing_accounts_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
        AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'a lab billing account is never deleted' USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF NEW.lab_member_id IS DISTINCT FROM OLD.lab_member_id
                    OR NEW.billing_start_month IS DISTINCT FROM OLD.billing_start_month
                    OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'a lab billing account keeps its lab, start month and creation time'
                    USING ERRCODE = 'check_violation';
            END IF;
            NEW.profile_version := OLD.profile_version + 1;
            NEW.updated_at := pg_catalog.clock_timestamp();
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_lab_billing_accounts_legal BEFORE UPDATE OR DELETE ON lab_billing_accounts "
               "FOR EACH ROW EXECUTE FUNCTION public.lab_billing_accounts_legal()")

    # ---- document numbers are gapless: a counter only ever moves up by one (P7-14, P7-24)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.document_counters_gapless() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
        AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'a document counter is never deleted' USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF NEW.series IS DISTINCT FROM OLD.series OR NEW.financial_year IS DISTINCT FROM OLD.financial_year
                    OR NEW.next_no IS DISTINCT FROM OLD.next_no + 1 THEN
                RAISE EXCEPTION 'a document counter only moves up by one' USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_document_counters_gapless BEFORE UPDATE OR DELETE ON document_counters "
               "FOR EACH ROW EXECUTE FUNCTION public.document_counters_gapless()")

    for table in APPEND_ONLY:
        op.execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    for table in TABLES:
        op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM network_app")
    op.execute("GRANT UPDATE (gstin) ON lab_billing_accounts TO network_app")
    op.execute("GRANT UPDATE (next_no) ON document_counters TO network_app")

    # ---- seed: price list v1 (₹0 everywhere, P7-1), read from the committed file — never a second copy
    data = json.loads(PRICE_LIST_V1.read_text())
    year, month = (int(part) for part in data["effective_from"].split("-"))
    op.execute(sa.text(
        "INSERT INTO billing_price_lists (version, effective_from, standard_monthly_paise, api_monthly_paise, "
        "order_completed_paise, abha_report_paise, api_order_paise, per_order_fee_enabled, gst_rate_bp, sac_code, "
        "source_note, content_sha256, loaded_by_actor_type, loaded_by) VALUES (1, :ef, :std, :api, :oc, :abha, "
        ":apio, :fee, :gst, :sac, :note, :sha, 'SYSTEM', 'migration:0052')").bindparams(
        ef=date(year, month, 1), std=data["standard_monthly_paise"], api=data["api_monthly_paise"],
        oc=data["order_completed_paise"], abha=data["abha_report_paise"], apio=data["api_order_paise"],
        fee=data["per_order_fee_enabled"], gst=data["gst_rate_bp"], sac=data["sac_code"], note=data["source_note"],
        sha=content_sha256(data)))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    for table in reversed(TABLES):
        op.drop_table(table)
    for function in ("usage_events_before_insert()", "billing_lab_only()", "lab_billing_accounts_legal()",
                     "document_counters_gapless()", "india_month(timestamptz)"):
        op.execute(f"DROP FUNCTION IF EXISTS public.{function}")
    for enum in NEW_ENUMS:
        enum.drop(op.get_bind(), checkfirst=True)
    # The message_template values stay (PostgreSQL cannot drop an enum value).
