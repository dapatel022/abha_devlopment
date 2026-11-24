"""The messaging adapter: the ONLY place a message would leave the network.

Release 1 (ecosystem phase) has one provider, ``capture``: the message stays in the local
``outgoing_messages`` table and nothing is sent anywhere. A real SMS/WhatsApp/email provider is an
owner decision (design §14 item 3; Indian SMS needs DLT registration) and plugs in here.
"""

from __future__ import annotations

from typing import Protocol

from app.config import get_settings
from app.messaging.models import OutgoingMessage


class MessageAdapter(Protocol):
    name: str

    async def send(self, message: OutgoingMessage, destination: str, body: str) -> None: ...


class CaptureAdapter:
    """Keeps the message on the machine. The row itself is the delivered copy."""
    name = "local-capture"

    async def send(self, message: OutgoingMessage, destination: str, body: str) -> None:
        return None


def get_adapter() -> MessageAdapter:
    provider = get_settings().MESSAGING_PROVIDER
    if provider == "capture":
        return CaptureAdapter()
    raise RuntimeError(f"unknown messaging provider {provider!r}")
