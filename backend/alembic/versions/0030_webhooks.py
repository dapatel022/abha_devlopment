"""Plan 04A task 5: signed webhooks — a per-member signing secret (encrypted; shown once) and the delivery log, which is
also the queue the worker drains with per-destination isolation. Webhook URLs are allowed for every member kind (labs
with their own software, clinics with their own EHR), still held for the operator's approval when changed (plan 02).

Revision ID: 0030_webhooks
Revises: 0029_orders
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0030_webhooks"
down_revision = "0029_orders"
branch_labels = None
depends_on = None

webhook_status = postgresql.ENUM("PENDING", "DELIVERED", "FAILED", name="webhook_status", create_type=False)
APP_ONLY_CHECK = ("kind = 'APP' OR (app_kind IS NULL AND abdm_client_id IS NULL AND pending_abdm_client_id IS NULL)")
OLD_APP_ONLY_CHECK = ("kind = 'APP' OR (app_kind IS NULL AND webhook_url IS NULL AND abdm_client_id IS NULL "
                      "AND pending_webhook_url IS NULL AND pending_abdm_client_id IS NULL)")


def _fk(name, table, nullable=False):
    return sa.Column(name, UUID(as_uuid=True), sa.ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=nullable)


def upgrade() -> None:
    op.drop_constraint("ck_members_app_fields", "members")
    op.create_check_constraint("ck_members_app_fields", "members", APP_ONLY_CHECK)
    webhook_status.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "member_webhook_secrets",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        _fk("member_id", "members"),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("hmac_key_fp", sa.String(16), nullable=False),
        sa.Column("enc_key_fp", sa.String(16), nullable=False),
        sa.Column("created_by_actor_type", sa.String(16), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("uq_member_webhook_secrets_active", "member_webhook_secrets", ["member_id"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL"))
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        _fk("member_id", "members"),
        _fk("event_id", "order_events"),
        _fk("order_id", "orders"),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", webhook_status, nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("leased_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.String(40), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("member_id", "event_id", name="uq_webhook_deliveries_member_event"),
    )
    op.create_index("ix_webhook_deliveries_due", "webhook_deliveries", ["available_at"],
                    postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index("ix_webhook_deliveries_member", "webhook_deliveries", ["member_id", "created_at"])
    for table in ("member_webhook_secrets", "webhook_deliveries"):
        op.execute(f"REVOKE DELETE, TRUNCATE ON {table} FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("webhook_deliveries")
    op.drop_table("member_webhook_secrets")
    webhook_status.drop(op.get_bind(), checkfirst=True)
    op.drop_constraint("ck_members_app_fields", "members")
    op.create_check_constraint("ck_members_app_fields", "members", OLD_APP_ONLY_CHECK)
