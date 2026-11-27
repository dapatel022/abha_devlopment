"""Queue a message in the caller's transaction; the outbox worker hands it to the adapter.

★ Transactional: if the change that caused the message rolls back (an invite that failed to
  save), the message and its outbox event vanish with it — no live link to a row that does not
  exist (a lesson from the pharmacy service, where the email was sent before the commit).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.members.models import Channel
from app.messaging.adapter import get_adapter
from app.messaging.models import MessageStatus, MessageTemplate, OutgoingMessage
from app.outbox.service import enqueue
from app.security import contacts, crypto


async def queue_message(db: AsyncSession, *, template: MessageTemplate, channel: Channel, destination: str,
                        body: str, sender_member_id=None, clinic_member_id=None,
                        app_action: bool = False) -> OutgoingMessage:
    """``destination`` must already be normalised (contacts.normalise_phone / normalise_email).
    ``sender_member_id``: plan 05 review round 1 (G-1) — the member whose ORDER caused a patient text (its per-phone
    budget); the database requires it on every patient order/result text. ``clinic_member_id``: review round 2 (H-1)
    — the clinic that order was placed for (an EHR app's budgets are per clinic); NULL for a family app.
    ``app_action``: review round 3 (J-2) — the text is caused by a family app's OWN action (its daily budget counts
    only these)."""
    protected = contacts.protect(destination, "phone" if channel.is_phone else "email")
    hmac_fp, enc_fp = contacts.current_fingerprints()
    message = OutgoingMessage(template=template, channel=channel, destination_digest=protected.digest,
                              destination_encrypted=protected.encrypted, destination_mask=protected.mask,
                              body_encrypted=crypto.encrypt(body), hmac_key_fp=hmac_fp, enc_key_fp=enc_fp,
                              sender_member_id=sender_member_id, clinic_member_id=clinic_member_id,
                              app_action=app_action)
    db.add(message)
    await db.flush()
    await enqueue(db, event_type="message.requested", payload={"message_id": message.id})
    return message


async def deliver(db: AsyncSession, message_id) -> None:
    """Outbox handler body. Idempotent: an already-delivered message is not sent again."""
    message = (await db.execute(select(OutgoingMessage).where(OutgoingMessage.id == message_id)
                                .with_for_update())).scalar_one_or_none()
    if message is None or message.status == MessageStatus.DELIVERED:
        return
    adapter = get_adapter()
    await adapter.send(message, crypto.decrypt(message.destination_encrypted), crypto.decrypt(message.body_encrypted))
    message.status = MessageStatus.DELIVERED
    message.provider = adapter.name
    message.delivered_at = datetime.now(timezone.utc)
    from app.messaging.templates import SECRET_TEMPLATES
    if adapter.name != "local-capture" and message.template in SECRET_TEMPLATES:
        # Plan 04A ruling M-2: a real provider has the text now; our copy must not keep a live link, code or OTP.
        # Review round 3 (security M-1): the body is BLANKED (NULL = the fixed marker) — the database refuses a new one.
        message.body_encrypted = None
        message.redacted_at = message.delivered_at


async def redact_old_secret_bodies(db: AsyncSession, hours: int, limit: int = 500) -> int:
    """Local capture keeps bodies readable for testing; after ``hours`` a body that carried a live secret is blanked —
    NULL, read back as the fixed marker (review round 3, security M-1) — on the database clock. Returns how many."""
    from sqlalchemy import func, text

    from app.messaging.templates import SECRET_TEMPLATES
    rows = (await db.execute(select(OutgoingMessage).where(
        OutgoingMessage.template.in_(sorted(SECRET_TEMPLATES)), OutgoingMessage.redacted_at.is_(None),
        OutgoingMessage.status == MessageStatus.DELIVERED,
        OutgoingMessage.created_at <= func.now() - text(f"interval '{int(hours)} hours'"))
        .limit(limit).with_for_update(skip_locked=True))).scalars().all()
    for message in rows:
        message.body_encrypted = None
        message.redacted_at = func.now()
    await db.flush()
    return len(rows)
