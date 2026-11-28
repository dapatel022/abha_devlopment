"""Imports every model module so Alembic and the mapper see all tables.

Add one import line here whenever a new models module is created.
"""
import app.abdm.models
import app.audit.models
import app.auth.models
import app.billing.models
import app.catalogue.models
import app.idempotency
import app.joining.models
import app.members.models
import app.messaging.models
import app.orders.models
import app.outbox.models
import app.people.models
import app.results.models
import app.webhooks.models  # noqa: F401
