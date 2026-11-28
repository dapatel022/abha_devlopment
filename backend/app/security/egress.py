"""Outbound HTTP host checks (P6-27), moved unchanged from ``app.webhooks.dispatcher`` (which re-exports them): HTTPS
only (local/test: ``http://127.0.0.1`` / ``localhost`` only), every resolved address public, a PINNED address returned
for the connection (no second DNS lookup), the Host header and TLS name kept. Used by signed webhooks and by the ABDM
health-information push (``app.abdm.transfer.push_page``)."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

from app.config import get_settings


class Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def system_getaddrinfo(host: str, port: int):
    return await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)


_getaddrinfo = system_getaddrinfo


def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    from app.members.profile import _EMBEDDING_V6
    if ip.version == 6 and (ip.ipv4_mapped is not None or any(ip in net for net in _EMBEDDING_V6)):
        return True
    return not ip.is_global or ip.is_multicast or ip.is_unspecified or ip.is_reserved


async def resolve_target(url: str, *, getaddrinfo=None) -> tuple[str, str, str | None]:
    """``(pinned URL, Host header, TLS server name)`` — or ``Refused``. ``getaddrinfo``: the resolver (default: this
    module's ``_getaddrinfo``, looked up at call time so tests can patch it)."""
    from app.members.profile import _normalised_host
    parts = urlsplit(url)
    if parts.username or parts.password or not parts.hostname:
        raise Refused("BAD_URL")
    host = _normalised_host(parts.hostname)
    if host is None:
        raise Refused("BAD_URL")
    local = get_settings().ENVIRONMENT in ("local", "test")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if parts.scheme == "http":
        if not (local and host in ("localhost", "127.0.0.1")):
            raise Refused("NOT_HTTPS")
        return urlunsplit(("http", f"127.0.0.1:{port}", parts.path or "/", parts.query, "")), parts.netloc, None
    if parts.scheme != "https":
        raise Refused("NOT_HTTPS")
    try:
        infos = await (getaddrinfo or _getaddrinfo)(host, port)
    except OSError:
        raise Refused("DNS_FAILED") from None
    addresses = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
        except ValueError:
            raise Refused("PRIVATE_ADDRESS") from None
    if not addresses or any(_blocked(ip) for ip in addresses):
        raise Refused("PRIVATE_ADDRESS")
    ip = addresses[0]
    netloc = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
    return urlunsplit(("https", netloc, parts.path or "/", parts.query, "")), parts.netloc, host
