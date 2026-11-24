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
                        body: str) -> OutgoingMessage:
    """``destination`` must already be normalised (contacts.normalise_phone / normalise_email)."""
    protected = contacts.protect(destination, "phone" if channel.is_phone else "email")
    hmac_fp, enc_fp = contacts.current_fingerprints()
    message = OutgoingMessage(template=template, channel=channel, destination_digest=protected.digest,
                              destination_encrypted=protected.encrypted, destination_mask=protected.mask,
                              body_encrypted=crypto.encrypt(body), hmac_key_fp=hmac_fp, enc_key_fp=enc_fp)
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
