"""Plan 07 review round 3 (fix list ``fix-r3.md``: N-2..N-5 and the security minors, in the database).

★ N-2 — the statements trigger names its two issue-path rules apart (the exclusive billing lock; this transaction's
  issue mark), so a test can pin each one (DONT-DO #79).
★ N-3 / data M-1 — ``tds_awaited``: a hold is for an APPROVED lab, the current or the previous India financial year, a
  quarter that has started, a quarter without a certificate yet, and no more than the lab owes at that moment; the
  database stamps ``recorded_at``; an operator's cancel is a CANCEL ROW (``cancels_id``: the same lab, amount, year
  and quarter; once per hold) — the table stays append-only. A TDS certificate (a ``TDS_DEDUCTED`` payment) names its
  financial year and quarter (``tds_financial_year``, ``tds_quarter``), which is how it settles a hold.
★ N-4 — a payment reference is unique per (lab, reference class, normalised reference) among live payments: the classes
  are MONEY (every method but a TDS certificate) and TDS; normalised = without spaces, dashes, dots and slashes, upper
  case — two STORED generated columns (``ref_class``, ``ref_normalised``). Older rows that now share a key get distinct
  ``occurrence`` numbers (oldest first) before the index is built.
★ N-5 — an invoice's lines add up to its taxable value and each tax head is its rate on that value (a DEFERRED check at
  commit: lines are inserted after their statement); a credit note is inserted only by the issue path (a usage
  reversal: issued with a statement of THIS transaction) or the waiver path (``billing_mark_waiver``, SECURITY DEFINER,
  owned by the owner role: it writes the waiver's audit row itself and a mark into the owner-only
  ``billing_credit_marks``; the credit-note trigger requires that mark for that note, lab, invoice and total).
★ security M-1 — a billing account starts no later than the current India month. security M-3 — an ABHA publication's
  ``published_at`` lies between the order's creation and now + 5 minutes. security M-4 — a DELIVERED webhook delivery
  has its ``delivered_at``.
★ The OWNER role (tests' set-up, migrations) stays exempt from the new rules, as from 0055's; it can drop any trigger.

Revision ID: 0056_money_round3
Revises: 0055_money_round2
"""
import importlib.util
import pathlib

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0056_money_round3"
down_revision = "0055_money_round2"
branch_labels = None
depends_on = None


def _previous():
    spec = importlib.util.spec_from_file_location("migration_0055",
                                                  pathlib.Path(__file__).with_name("0055_money_round2.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V55 = _previous()
SEARCH_PATH, XACT, IS_OWNER, _raise = V55.SEARCH_PATH, V55.XACT, V55.IS_OWNER, V55._raise
TODAY = "(pg_catalog.now() AT TIME ZONE 'Asia/Kolkata')::date"
REF_CLASS = "(CASE WHEN {t}method = 'TDS_DEDUCTED' THEN 'TDS' ELSE 'MONEY' END)"
REF_NORMALISED = "pg_catalog.upper(pg_catalog.translate({t}provider_ref, ' -./', ''))"

# ---------------------------------------------------------------------------------------------------------- N-2
STATEMENTS_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.statements_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    BEGIN
        NEW.issue_xact := {XACT};
        IF NOT ({IS_OWNER}) THEN
            IF NOT public.billing_lock_held() THEN
                {_raise("a statement is inserted only by the issue path: under the exclusive billing lock")}
            END IF;
            IF NOT public.billing_issue_marked(NEW.lab_member_id, NEW.billing_month) THEN
                {_raise("a statement is inserted only by the issue path: with this transaction''s issue mark")}
            END IF;
            PERFORM public.billing_month_rules(NEW.lab_member_id, NEW.billing_month);
        END IF;
        IF NEW.invoice_no IS NOT NULL THEN
            PERFORM public.billing_number_from_counter(NEW.invoice_no, NEW.financial_year, 'INVOICE');
        END IF;
        RETURN NEW;
    END $$"""

# ---------------------------------------------------------------------------------------------------------- N-5
STATEMENTS_ADD_UP = f"""
    CREATE OR REPLACE FUNCTION public.statements_add_up() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    DECLARE
        lines bigint;
    BEGIN
        IF {IS_OWNER} THEN
            RETURN NULL;
        END IF;
        SELECT coalesce(sum(l.amount_paise), 0) INTO lines FROM public.statement_lines l WHERE l.statement_id = NEW.id;
        IF lines <> NEW.taxable_paise
                OR NEW.cgst_paise <> (NEW.taxable_paise * NEW.cgst_rate_bp + 5000) / 10000
                OR NEW.sgst_paise <> (NEW.taxable_paise * NEW.sgst_rate_bp + 5000) / 10000
                OR NEW.igst_paise <> (NEW.taxable_paise * NEW.igst_rate_bp + 5000) / 10000 THEN
            {_raise("an invoice''s total is its lines plus tax (the lines add up to its taxable value, each tax head is "
                    "its rate on that value)")}
        END IF;
        RETURN NULL;
    END $$"""

MARK_WAIVER = f"""
    CREATE OR REPLACE FUNCTION public.billing_mark_waiver(note uuid, lab uuid, against uuid, total bigint, reason text,
                                                          actor_key uuid, actor_type text, actor_user text)
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER {SEARCH_PATH} AS $$
    BEGIN
        IF NOT public.billing_lock_held() THEN
            {_raise("a waiver is issued only under the exclusive billing lock")}
        END IF;
        IF note IS NULL OR total IS NULL OR total <= 0 OR actor_type IS NULL OR NOT EXISTS (
                SELECT 1 FROM public.statements s WHERE s.id = against AND s.lab_member_id = lab
                AND s.kind <> 'STATEMENT') THEN
            {_raise("a waiver names a money-due invoice of its lab and a positive total")}
        END IF;
        PERFORM reason::public.billing_waiver_reason;
        INSERT INTO public.billing_credit_marks (xact, credit_note_id, lab_member_id, against_statement_id, total_paise)
            VALUES ({XACT}, note, lab, against, total);
        INSERT INTO public.audit_events (actor_key_id, actor_type, actor_user_id, action, subject_type, subject_id,
                                         member_id, detail)
            VALUES (actor_key, actor_type, actor_user, 'billing.waiver_issued', 'credit_note', note::text, lab,
                    pg_catalog.jsonb_build_object('credit_note_id', note, 'against_statement_id', against,
                                                  'amount_paise', total, 'reason', reason));
    END $$"""

WAIVER_MARKED = f"""
    CREATE OR REPLACE FUNCTION public.billing_waiver_marked(note uuid, lab uuid, against uuid, total bigint)
    RETURNS boolean LANGUAGE sql VOLATILE SECURITY DEFINER {SEARCH_PATH} AS $$
        SELECT EXISTS (SELECT 1 FROM public.billing_credit_marks m WHERE m.xact = {XACT} AND m.credit_note_id = note
                       AND m.lab_member_id = lab AND m.against_statement_id = against AND m.total_paise = total)
    $$"""

_CREDIT_PATH = f"""
        IF NOT ({IS_OWNER}) THEN
            IF NEW.kind = 'USAGE_REVERSAL' THEN
                IF NOT EXISTS (SELECT 1 FROM public.statements s WHERE s.id = NEW.issued_with_statement_id
                               AND s.lab_member_id = NEW.lab_member_id AND s.issue_xact = {XACT}) THEN
                    {_raise("a credit note is issued only by the waiver or issue path (a usage reversal with a "
                            "statement of this transaction)")}
                END IF;
            ELSIF NOT public.billing_waiver_marked(NEW.id, NEW.lab_member_id, NEW.against_statement_id,
                                                   NEW.total_paise) THEN
                {_raise("a credit note is issued only by the waiver or issue path (this transaction''s waiver mark "
                        "for this note)")}
            END IF;
        END IF;
        RETURN NEW;
    END $$"""
CREDIT_NOTES_LEGAL = V55.CREDIT_NOTES_LEGAL.replace("        RETURN NEW;\n    END $$", _CREDIT_PATH)

# ---------------------------------------------------------------------------------------------------------- N-3
UNPAID = f"""
    CREATE OR REPLACE FUNCTION public.billing_lab_unpaid(lab uuid) RETURNS bigint LANGUAGE sql STABLE {SEARCH_PATH}
    AS $$
        SELECT GREATEST(
            coalesce((SELECT sum(s.total_paise) FROM public.statements s WHERE s.lab_member_id = lab
                      AND s.kind <> 'STATEMENT'), 0)
            - coalesce((SELECT sum(c.total_paise) FROM public.credit_notes c WHERE c.lab_member_id = lab), 0)
            - coalesce((SELECT sum(p.amount_paise) FROM public.payments p WHERE p.lab_member_id = lab
                        AND p.kind = 'PAYMENT'), 0)
            + coalesce((SELECT sum(p.amount_paise) FROM public.payments p WHERE p.lab_member_id = lab
                        AND p.kind = 'REVERSAL'), 0), 0)::bigint
    $$"""

TDS_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.tds_awaited_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    DECLARE
        today date := {TODAY};
        fy_start integer;
        year_start integer;
        original record;
    BEGIN
        IF {IS_OWNER} THEN
            RETURN NEW;
        END IF;
        NEW.recorded_at := pg_catalog.clock_timestamp();
        IF NEW.cancels_id IS NOT NULL THEN
            SELECT t.lab_member_id, t.amount_paise, t.financial_year, t.quarter, t.cancels_id INTO original
                FROM public.tds_awaited t WHERE t.id = NEW.cancels_id;
            IF original.lab_member_id IS DISTINCT FROM NEW.lab_member_id OR original.cancels_id IS NOT NULL
                    OR original.amount_paise <> NEW.amount_paise OR original.financial_year <> NEW.financial_year
                    OR original.quarter <> NEW.quarter THEN
                {_raise("a cancel row repeats the hold it cancels (same lab, amount, year and quarter; never a cancel)")}
            END IF;
            RETURN NEW;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.members m WHERE m.id = NEW.lab_member_id
                       AND m.verification_status = 'APPROVED') THEN
            {_raise("TDS awaited is recorded only for an approved lab")}
        END IF;
        fy_start := CASE WHEN pg_catalog.date_part('month', today) >= 4 THEN pg_catalog.date_part('year', today)
                         ELSE pg_catalog.date_part('year', today) - 1 END;
        year_start := pg_catalog.substr(NEW.financial_year, 1, 4)::integer;
        IF year_start NOT IN (fy_start, fy_start - 1)
                OR pg_catalog.substr(NEW.financial_year, 6, 2)::integer <> (year_start + 1) % 100 THEN
            {_raise("TDS awaited is for the current or the previous financial year (written like 2026-27)")}
        END IF;
        IF pg_catalog.make_date(CASE WHEN NEW.quarter = 4 THEN year_start + 1 ELSE year_start END,
                                CASE NEW.quarter WHEN 1 THEN 4 WHEN 2 THEN 7 WHEN 3 THEN 10 ELSE 1 END, 1) > today THEN
            {_raise("TDS awaited is for a quarter that has started")}
        END IF;
        IF EXISTS (SELECT 1 FROM public.payments p WHERE p.lab_member_id = NEW.lab_member_id AND p.kind = 'PAYMENT'
                   AND p.method = 'TDS_DEDUCTED' AND p.tds_financial_year = NEW.financial_year
                   AND p.tds_quarter = NEW.quarter
                   AND NOT EXISTS (SELECT 1 FROM public.payments r WHERE r.reverses_payment_id = p.id)) THEN
            {_raise("TDS awaited is never recorded for a quarter whose certificate is recorded")}
        END IF;
        IF NEW.amount_paise > public.billing_lab_unpaid(NEW.lab_member_id) THEN
            {_raise("TDS awaited is no more than the lab owes")}
        END IF;
        RETURN NEW;
    END $$"""

# ---------------------------------------------------------------------------------------------------------- N-4
_PAYMENTS_MATCH_55 = ("FROM public.payments p WHERE p.kind = 'PAYMENT' AND p.provider = NEW.provider\n"
                      "                    AND p.lab_member_id = NEW.lab_member_id AND p.method = NEW.method\n"
                      "                    AND p.provider_ref = NEW.provider_ref;")
_PAYMENTS_MATCH = ("FROM public.payments p WHERE p.kind = 'PAYMENT' AND p.lab_member_id = NEW.lab_member_id\n"
                   f"                    AND {REF_CLASS.format(t='p.')} = {REF_CLASS.format(t='NEW.')}\n"
                   f"                    AND {REF_NORMALISED.format(t='p.')} = {REF_NORMALISED.format(t='NEW.')};")
_TDS_NAMED = f"""
            IF NEW.method = 'TDS_DEDUCTED' AND (NEW.tds_financial_year IS NULL OR NEW.tds_quarter IS NULL) THEN
                {_raise("a TDS certificate names its financial year and quarter")}
            END IF;
            NEW.occurrence := earlier + 1;"""
_REVERSAL_55 = "OR original.provider_ref <> NEW.provider_ref THEN"
_REVERSAL = ("OR original.provider_ref <> NEW.provider_ref\n"
             "                    OR original.tds_financial_year IS DISTINCT FROM NEW.tds_financial_year\n"
             "                    OR original.tds_quarter IS DISTINCT FROM NEW.tds_quarter THEN")
PAYMENTS_LEGAL = (V55.PAYMENTS_LEGAL.replace(_PAYMENTS_MATCH_55, _PAYMENTS_MATCH)
                  .replace("\n            NEW.occurrence := earlier + 1;", _TDS_NAMED)
                  .replace("p.provider, p.provider_ref, p.occurrence", "p.provider, p.provider_ref, p.occurrence, "
                           "p.tds_financial_year, p.tds_quarter")
                  .replace(_REVERSAL_55, _REVERSAL))
RENUMBER = f"""
    WITH ranked AS (
        SELECT p.id, pg_catalog.row_number() OVER (
            PARTITION BY p.lab_member_id, {REF_CLASS.format(t='p.')}, {REF_NORMALISED.format(t='p.')}
            ORDER BY p.recorded_at, p.occurrence, p.id) AS n
        FROM payments p WHERE p.kind = 'PAYMENT')
    UPDATE payments p SET occurrence = r.n FROM ranked r WHERE p.id = r.id AND p.occurrence <> r.n"""
RENUMBER_REVERSALS = ("UPDATE payments r SET occurrence = p.occurrence FROM payments p WHERE r.kind = 'REVERSAL' "
                      "AND r.reverses_payment_id = p.id AND r.occurrence <> p.occurrence")

# ---------------------------------------------------------------------------------------------- security M-1, M-3, M-4
ACCOUNTS_START_54 = f"""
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
        END $$"""
ACCOUNTS_START = ACCOUNTS_START_54.replace("            RETURN NEW;\n        END $$", f"""            IF NOT ({IS_OWNER})
                    AND NEW.billing_start_month > public.india_month(pg_catalog.now()) THEN
                {_raise("a billing account starts no later than the current India month")}
            END IF;
            RETURN NEW;
        END $$""")
ABHA_LEGAL = V55.ABHA_LEGAL.replace("        RETURN NEW;\n    END $$", f"""        IF NOT ({IS_OWNER}) AND (NEW.published_at IS NULL
                OR NEW.published_at < (SELECT o.created_at FROM public.orders o WHERE o.id = NEW.order_id)
                OR NEW.published_at > pg_catalog.clock_timestamp() + interval '5 minutes') THEN
            {_raise("an ABHA publication''s published_at lies between the order and now (a few minutes of clock "
                    "difference allowed)")}
        END IF;
        RETURN NEW;
    END $$""")
WEBHOOK_LEGAL = V55.WEBHOOK_LEGAL.replace("        IF NOT (" + IS_OWNER + ") THEN\n", f"""        IF NOT ({IS_OWNER}) THEN
            IF NEW.status = 'DELIVERED' AND NEW.delivered_at IS NULL THEN
                {_raise("a DELIVERED delivery has its delivery time")}
            END IF;
""", 1)

for _old, _new in ((V55.CREDIT_NOTES_LEGAL, CREDIT_NOTES_LEGAL), (V55.PAYMENTS_LEGAL, PAYMENTS_LEGAL),
                   (ACCOUNTS_START_54, ACCOUNTS_START), (V55.ABHA_LEGAL, ABHA_LEGAL),
                   (V55.WEBHOOK_LEGAL, WEBHOOK_LEGAL)):
    assert _old != _new, "a 0056 body was not derived"
assert "tds_financial_year IS DISTINCT FROM" in PAYMENTS_LEGAL and "pg_catalog.upper" in PAYMENTS_LEGAL \
    and "a TDS certificate names" in PAYMENTS_LEGAL, "payments_legal was not fully derived"

_INDEX_55 = ("provider", "lab_member_id", "method", "provider_ref", "occurrence")
_INDEX = ("lab_member_id", "ref_class", "ref_normalised", "occurrence")


def upgrade() -> None:
    # ---- N-2
    op.execute(STATEMENTS_LEGAL)

    # ---- N-5: invoices add up; credit notes only from the issue or waiver path
    op.execute(STATEMENTS_ADD_UP)
    op.execute("CREATE CONSTRAINT TRIGGER trg_statements_add_up AFTER INSERT ON statements DEFERRABLE INITIALLY "
               "DEFERRED FOR EACH ROW EXECUTE FUNCTION public.statements_add_up()")
    op.create_table(
        "billing_credit_marks",
        sa.Column("xact", sa.BigInteger(), primary_key=True),
        sa.Column("credit_note_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("lab_member_id", UUID(as_uuid=True), nullable=False),
        sa.Column("against_statement_id", UUID(as_uuid=True), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
    )
    op.execute("REVOKE ALL ON billing_credit_marks FROM network_app")
    op.execute(MARK_WAIVER)
    op.execute(WAIVER_MARKED)
    for function in ("billing_mark_waiver(uuid, uuid, uuid, bigint, text, uuid, text, text)",
                     "billing_waiver_marked(uuid, uuid, uuid, bigint)"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{function} TO network_app")
    op.execute(CREDIT_NOTES_LEGAL)

    # ---- N-3 / data M-1: TDS awaited — plausible, cancellable by a row, settled by its quarter's certificate
    op.add_column("payments", sa.Column("tds_financial_year", sa.String(7), nullable=True))
    op.add_column("payments", sa.Column("tds_quarter", sa.SmallInteger(), nullable=True))
    op.create_check_constraint(
        "ck_payments_tds_quarter", "payments",
        "(tds_financial_year IS NULL) = (tds_quarter IS NULL) AND (tds_financial_year IS NULL OR "
        "(method = 'TDS_DEDUCTED' AND tds_financial_year ~ '^[0-9]{4}-[0-9]{2}$' AND tds_quarter BETWEEN 1 AND 4))")
    op.add_column("tds_awaited", sa.Column("cancels_id", UUID(as_uuid=True),
                                           sa.ForeignKey("tds_awaited.id", ondelete="RESTRICT"), nullable=True))
    op.create_index("uq_tds_awaited_cancels", "tds_awaited", ["cancels_id"], unique=True,
                    postgresql_where=sa.text("cancels_id IS NOT NULL"))
    op.execute(UNPAID)
    op.execute(TDS_LEGAL)
    op.execute("CREATE TRIGGER trg_tds_awaited_legal BEFORE INSERT ON tds_awaited FOR EACH ROW "
               "EXECUTE FUNCTION public.tds_awaited_legal()")

    # ---- N-4: one live payment per (lab, reference class, normalised reference); older rows renumbered first
    op.add_column("payments", sa.Column("ref_class", sa.String(5), sa.Computed(REF_CLASS.format(t=""), persisted=True),
                                        nullable=False))
    op.add_column("payments", sa.Column("ref_normalised", sa.String(64),
                                        sa.Computed(REF_NORMALISED.format(t=""), persisted=True), nullable=False))
    op.drop_index("uq_payments_ref", table_name="payments")
    op.execute("ALTER TABLE payments DISABLE TRIGGER trg_payments_append_only")
    op.execute(RENUMBER)
    op.execute(RENUMBER_REVERSALS)
    op.execute("ALTER TABLE payments ENABLE TRIGGER trg_payments_append_only")
    op.create_index("uq_payments_ref", "payments", list(_INDEX), unique=True,
                    postgresql_where=sa.text("kind = 'PAYMENT'"))
    op.execute(PAYMENTS_LEGAL)

    # ---- security M-1, M-3, M-4
    op.execute(ACCOUNTS_START)
    op.execute(ABHA_LEGAL)
    op.execute(WEBHOOK_LEGAL)


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute(V55.WEBHOOK_LEGAL)
    op.execute(V55.ABHA_LEGAL)
    op.execute(ACCOUNTS_START_54)
    op.execute(V55.PAYMENTS_LEGAL)
    op.drop_index("uq_payments_ref", table_name="payments")
    op.create_index("uq_payments_ref", "payments", list(_INDEX_55), unique=True,
                    postgresql_where=sa.text("kind = 'PAYMENT'"))
    op.drop_column("payments", "ref_normalised")
    op.drop_column("payments", "ref_class")
    op.execute("DROP TRIGGER IF EXISTS trg_tds_awaited_legal ON tds_awaited")
    op.execute("DROP FUNCTION IF EXISTS public.tds_awaited_legal()")
    op.execute("DROP FUNCTION IF EXISTS public.billing_lab_unpaid(uuid)")
    op.drop_index("uq_tds_awaited_cancels", table_name="tds_awaited")
    op.drop_column("tds_awaited", "cancels_id")
    op.drop_constraint("ck_payments_tds_quarter", "payments")
    op.drop_column("payments", "tds_quarter")
    op.drop_column("payments", "tds_financial_year")
    op.execute(V55.CREDIT_NOTES_LEGAL)
    for function in ("billing_mark_waiver(uuid, uuid, uuid, bigint, text, uuid, text, text)",
                     "billing_waiver_marked(uuid, uuid, uuid, bigint)"):
        op.execute(f"DROP FUNCTION IF EXISTS public.{function}")
    op.drop_table("billing_credit_marks")
    op.execute("DROP TRIGGER IF EXISTS trg_statements_add_up ON statements")
    op.execute("DROP FUNCTION IF EXISTS public.statements_add_up()")
    op.execute(V55.STATEMENTS_LEGAL)
