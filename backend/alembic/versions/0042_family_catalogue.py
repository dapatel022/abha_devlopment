"""Plan 05 task 1: which catalogue tests a family app may order with no doctor (ruling P5-2, owner decision OD-1).

``catalogue_tests.family_rule`` (enum ``family_order_rule``): NOT NULL, default NOT_ALLOWED (every entry the operator
adds needs a doctor until someone decides otherwise). SEED entries are back-filled from the frozen seed v3 lists below
(the loader keeps them in step afterwards).

Revision ID: 0042_family_catalogue
Revises: 0041_plan04b_final
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0042_family_catalogue"
down_revision = "0041_plan04b_final"
branch_labels = None
depends_on = None

#: FROZEN copy of seed v3's lists (a migration never imports a seed file that may change later).
NOT_ALLOWED = ("HIV_SCREEN", "HBSAG", "HCV_AB", "PT", "INR", "PT_INR", "MALARIA_AG", "DENGUE_NS1", "DENGUE_IGM",
               "WIDAL", "URINE_CS", "STOOL_RE", "AMYLASE", "LIPASE", "PERIPHERAL_SMEAR")
ADULTS_ONLY = ("BHCG", "URINE_PREG", "PSA")


def _in(codes: tuple[str, ...]) -> str:
    return ", ".join(f"'{c}'" for c in codes)


def upgrade() -> None:
    rule = postgresql.ENUM("ALLOWED", "ADULTS_ONLY", "NOT_ALLOWED", name="family_order_rule")
    rule.create(op.get_bind())
    op.add_column("catalogue_tests", sa.Column("family_rule", postgresql.ENUM(name="family_order_rule",
                                                                              create_type=False),
                                               nullable=False, server_default=sa.text("'NOT_ALLOWED'")))
    op.execute("UPDATE catalogue_tests SET family_rule = CASE "
               f"WHEN code IN ({_in(NOT_ALLOWED)}) THEN 'NOT_ALLOWED' "
               f"WHEN code IN ({_in(ADULTS_ONLY)}) THEN 'ADULTS_ONLY' "
               "ELSE 'ALLOWED' END::family_order_rule WHERE source = 'SEED'")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade
    refuse_destructive_downgrade()
    op.drop_column("catalogue_tests", "family_rule")
    op.execute("DROP TYPE family_order_rule")
