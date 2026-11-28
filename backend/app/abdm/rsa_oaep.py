"""RSA-OAEP with SHA-1 for identifiers sent to the ABHA service (research §2.3: ``RSA/ECB/OAEPWithSHA-1AndMGF1Padding``
— SHA-1 for the digest AND the MGF; most libraries default to SHA-256 and fail silently as "wrong number").
``ABHA_CERT`` / ``PHR_CERT`` keys are cached for ``ABDM_CERT_CACHE_SECONDS``."""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import Awaitable, Callable
from typing import Literal

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

_PEM_HEAD = "-----BEGIN PUBLIC KEY-----"


def _load(public_key: str) -> rsa.RSAPublicKey:
    text = (public_key or "").strip()
    if not text.startswith("-----BEGIN"):
        body = "".join(text.split())
        text = f"{_PEM_HEAD}\n" + "\n".join(body[i:i + 64] for i in range(0, len(body), 64)) + "\n-----END PUBLIC KEY-----"
    try:
        key = serialization.load_pem_public_key(text.encode("ascii"))
    except Exception as exc:
        raise ValueError("not an RSA public key") from exc
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("not an RSA public key")
    return key


def encrypt_oaep_sha1(plaintext: str, public_key: str) -> str:
    key = _load(public_key)
    ct = key.encrypt(plaintext.encode("utf-8"),
                     padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None))
    return base64.b64encode(ct).decode("ascii")


class CertificateCache:
    """``fetch(kind)`` is injected (the ABHA_CERT / PHR_CERT sync call) so this stays testable without a network."""

    def __init__(self, fetch: Callable[[str], Awaitable[str]], *, ttl_seconds: float,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._fetch, self._ttl, self._clock = fetch, ttl_seconds, clock
        self._cache: dict[str, tuple[float, str]] = {}
        self._lock = asyncio.Lock()

    async def get(self, kind: Literal["abha", "phr"]) -> str:
        async with self._lock:
            hit = self._cache.get(kind)
            if hit is not None and self._clock() < hit[0]:
                return hit[1]
            key = await self._fetch(kind)
            self._cache[kind] = (self._clock() + self._ttl, key)
            return key

    def clear(self) -> None:
        self._cache.clear()
