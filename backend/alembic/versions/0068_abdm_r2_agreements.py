"""Plan 06 review round 2 — whose "yes" (fix list Q-1).

- ``abha_agreements.question_version`` (Q-1): every agreement row names the question it answered — ``ABHA_Q1`` ("Add
  the results of this order to your ABHA record?") or ``ABDM_PHR_LINK_1`` (a link from the person's own ABHA app;
  ``results.abha.QUESTIONS``). Older rows: the PHR-app links get ``ABDM_PHR_LINK_1``, every other row ``ABHA_Q1`` (the
  only question ever shown since plan 04B round 3). The append-only guard is lifted for that one UPDATE inside this
  migration (DONT-DO #92) and restored; ``ck_abha_agreements_question`` ties the version to the channel. The column
  keeps ``ABHA_Q1`` as its default (ledger Ruling R2-2: the code always names it; a SECOND wording must drop the
  default in its own migration so nothing can be recorded against the wrong question).
- ``trg_abha_agreements_no_clinic`` (Q-1, reverses round 1's P-3): a clinic's or EHR's "agree" is the clinic's
  statement (an audit row), never the patient's agreement — the database refuses NEW ``CLINIC`` rows. Older CLINIC rows
  stay (append-only history) and the gate never counts them.

Revision ID: 0068_abdm_r2_agreements
Revises: 0067_abdm_r1_publication_clock
"""
import sqlalchemy as sa

from alembic import op

revision = "0068_abdm_r2_agreements"
down_revision = "0067_abdm_r1_publication_clock"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
QUESTION_CHECK = ("question_version IN ('ABHA_Q1', 'ABDM_PHR_LINK_1') "
                  "AND (channel = 'ABDM_PHR_LINK') = (question_version = 'ABDM_PHR_LINK_1')")
NO_CLINIC = f"""
CREATE OR REPLACE FUNCTION abha_agreements_no_clinic() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
BEGIN
    IF NEW.channel::text = 'CLINIC' THEN
        RAISE EXCEPTION 'a clinic''s answer is its statement, never the patient''s agreement (plan 06 review round 2, '
            'Q-1)' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""


def upgrade() -> None:
    op.add_column("abha_agreements", sa.Column("question_version", sa.String(32), nullable=False,
                                               server_default=sa.text("'ABHA_Q1'")))
    op.execute("ALTER TABLE abha_agreements DISABLE TRIGGER trg_abha_agreements_append_only")
    op.execute("UPDATE abha_agreements SET question_version = 'ABDM_PHR_LINK_1' WHERE channel = 'ABDM_PHR_LINK'")
    op.execute("ALTER TABLE abha_agreements ENABLE TRIGGER trg_abha_agreements_append_only")
    op.create_check_constraint("ck_abha_agreements_question", "abha_agreements", QUESTION_CHECK)
    op.execute(NO_CLINIC)
    op.execute("CREATE TRIGGER trg_abha_agreements_no_clinic BEFORE INSERT ON abha_agreements FOR EACH ROW "
               "EXECUTE FUNCTION abha_agreements_no_clinic()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("DROP TRIGGER trg_abha_agreements_no_clinic ON abha_agreements")
    op.execute("DROP FUNCTION abha_agreements_no_clinic()")
    op.drop_constraint("ck_abha_agreements_question", "abha_agreements", type_="check")
    op.drop_column("abha_agreements", "question_version")
