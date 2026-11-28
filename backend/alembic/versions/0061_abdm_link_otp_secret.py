"""Plan 06 (found by the full suite): the ABDM link code (``ABDM_LINK_OTP``, a live one-time code) joins the templates
whose delivered bodies may be redacted (app.messaging.templates.SECRET_TEMPLATES; DONT-DO #56). The function is
0051's, with the list extended — loaded from that migration so the two cannot differ in anything else.

Revision ID: 0061_abdm_link_otp_secret
Revises: 0060_abha_attempt_initiator
"""
import importlib.util
import pathlib

from alembic import op

revision = "0061_abdm_link_otp_secret"
down_revision = "0060_abha_attempt_initiator"
branch_labels = None
depends_on = None


def _v51():
    spec = importlib.util.spec_from_file_location("migration_0051",
                                                  pathlib.Path(__file__).with_name("0051_family_round3.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V51 = _v51()
OLD_LIST = ", ".join(f"'{t}'" for t in V51.SECRET)
NEW_LIST = ", ".join(f"'{t}'" for t in sorted((*V51.SECRET, "ABDM_LINK_OTP")))
assert OLD_LIST in V51.OUTGOING_LEGAL


def upgrade() -> None:
    op.execute(V51.OUTGOING_LEGAL.replace(OLD_LIST, NEW_LIST))


def downgrade() -> None:
    op.execute(V51.OUTGOING_LEGAL)
