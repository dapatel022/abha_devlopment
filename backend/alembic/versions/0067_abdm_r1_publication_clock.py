"""Plan 06 review round 1 — a publication tolerates the host clock running ahead of the database's.

An order's ``created_at`` is written from the HOST clock (plan 04A, ``default=_now``); an ABHA publication's
``published_at`` from the DATABASE clock (``func.now()``, DONT-DO #30). 0056's rule allowed 5 minutes of difference
above ("not after now") but none below ("not before the order"): with the dev database ~2 s behind the host (NB-020),
a report linked within 2 s of its order was refused and the ABDM link callback failed. The lower bound now allows the
same 5 minutes; a time further before the order is still refused.

Revision ID: 0067_abdm_r1_publication_clock
Revises: 0066_abdm_r1_discovery
"""
import importlib.util
import pathlib

from alembic import op

revision = "0067_abdm_r1_publication_clock"
down_revision = "0066_abdm_r1_discovery"
branch_labels = None
depends_on = None


def _v56():
    path = pathlib.Path(__file__).with_name("0056_money_round3.py")
    spec = importlib.util.spec_from_file_location("migration_0056", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V56 = _v56()
OLD = "OR NEW.published_at < (SELECT o.created_at FROM public.orders o WHERE o.id = NEW.order_id)"
NEW = ("OR NEW.published_at < (SELECT o.created_at - interval '5 minutes' FROM public.orders o "
       "WHERE o.id = NEW.order_id)")
assert OLD in V56.ABHA_LEGAL, "0056's publication rule changed"
ABHA_LEGAL = V56.ABHA_LEGAL.replace(OLD, NEW)


def upgrade() -> None:
    op.execute(ABHA_LEGAL)


def downgrade() -> None:
    op.execute(V56.ABHA_LEGAL)
