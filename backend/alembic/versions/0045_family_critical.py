"""Plan 05 task 6: critical results on orders with no doctor (ruling P5-13, owner decision OD-3).

- ``critical_alerts.kind`` (``critical_alert_kind``: DOCTOR_ORDER / NO_DOCTOR), back-filled DOCTOR_ORDER, and
  ``ck_critical_alerts_kind``: NO_DOCTOR exactly when there is no doctor.
- ``ck_critical_alerts_role`` adds LAB (the lab recorded "patient contacted") and APP_USER (the family app, naming the
  person). The legal-transition trigger (set once from NULL) is unchanged and covers them.
- Contact kinds PATIENT and LAB_REMINDER; message templates CRITICAL_NO_DOCTOR_LAB and its one reminder.

Revision ID: 0045_family_critical
Revises: 0044_family_results
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0045_family_critical"
down_revision = "0044_family_results"
branch_labels = None
depends_on = None

NEW_VALUES = {"critical_contact_kind": ("PATIENT", "LAB_REMINDER"),
              "message_template": ("CRITICAL_NO_DOCTOR_LAB", "CRITICAL_NO_DOCTOR_LAB_REMINDER")}


def upgrade() -> None:
    bind = op.get_bind()
    missing = bind.execute(sa.text("SELECT count(*) FROM critical_alerts WHERE doctor_id IS NULL")).scalar_one()
    if missing:
        raise RuntimeError(f"{missing} critical alerts without a doctor exist (only tests wrote such rows); reset the "
                           "dev volume")
    for type_name, values in NEW_VALUES.items():
        for value in values:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")
    postgresql.ENUM("DOCTOR_ORDER", "NO_DOCTOR", name="critical_alert_kind").create(bind)
    op.add_column("critical_alerts", sa.Column("kind", postgresql.ENUM(name="critical_alert_kind", create_type=False),
                                               nullable=False, server_default="DOCTOR_ORDER"))
    op.create_check_constraint("ck_critical_alerts_kind", "critical_alerts", "(kind = 'NO_DOCTOR') = (doctor_id IS NULL)")
    op.drop_constraint("ck_critical_alerts_role", "critical_alerts", type_="check")
    op.create_check_constraint("ck_critical_alerts_role", "critical_alerts",
                               "acknowledged_role IS NULL OR acknowledged_role IN ('DOCTOR', 'CLINIC_ADMIN', 'API_KEY', "
                               "'LAB', 'APP_USER')")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_constraint("ck_critical_alerts_role", "critical_alerts", type_="check")
    op.create_check_constraint("ck_critical_alerts_role", "critical_alerts",
                               "acknowledged_role IS NULL OR acknowledged_role IN ('DOCTOR', 'CLINIC_ADMIN', 'API_KEY')")
    op.drop_constraint("ck_critical_alerts_kind", "critical_alerts", type_="check")
    op.drop_column("critical_alerts", "kind")
    op.execute("DROP TYPE critical_alert_kind")
    # The added enum values stay (PostgreSQL cannot drop one); nothing uses them after a downgrade.
