"""Callback-token verification (security review C-1; P6-6; Part B task B8 binds it to ABDM's REAL keys).

A pluggable seam: ``verifier()`` returns the configured ``CallbackTokenVerifier``.
- ``PresenceVerifier`` — a non-empty bearer token (local/test only: the settings refuse it elsewhere with ABDM on).
- ``JwtVerifier`` — an RS256 JWT: the signature against the configured public keys and/or a JWKS (cached
  ``ABDM_CERT_CACHE_SECONDS``), then the issuer, the audience (a string or a list containing ours), ``exp`` (required)
  and ``nbf``, with ``ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS``. Any other ``alg`` (``none`` included) is refused.

No JWT library is installed and none was added (the plan names no new runtime dependency): this is ~80 lines over
``cryptography``'s RSASSA-PKCS1-v1_5 with SHA-256. The token and its claims are never logged or stored.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Protocol

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.abdm.models import AbdmDropReason
from app.config import get_settings

logger = logging.getLogger(__name__)

ALLOWED_ALGS = frozenset({"RS256"})
#: Review round 1 (P-13): how far in the future a token's ``iat`` may lie (clock skew).
IAT_SKEW_SECONDS = 60


def _number(value: object) -> bool:
    """Review round 2 (security M-4): a FINITE number — a NaN ``exp`` never expired, a NaN ``iat`` skipped the lifetime
    check, an infinite one overflowed the arithmetic."""
    import math
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def expiry_of(token: str) -> float:
    """The ``exp`` of a token ALREADY VERIFIED by ``JwtVerifier`` (the replay store keeps it that long)."""
    return float(json.loads(_b64url(token.split(".")[1]))["exp"])


class CallbackTokenVerifier(Protocol):
    async def verify(self, token: str) -> AbdmDropReason | None:
        """None when the token is acceptable, else the drop reason."""


from app.security.rsa_keys import load_public_key  # noqa: E402 — moved (P6-1 scan); re-exported


def _b64url(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _jwk_key(jwk: dict) -> rsa.RSAPublicKey | None:
    if jwk.get("kty") != "RSA" or jwk.get("use", "sig") != "sig":
        return None
    try:
        n = int.from_bytes(_b64url(jwk["n"]), "big")
        e = int.from_bytes(_b64url(jwk["e"]), "big")
        return rsa.RSAPublicNumbers(e, n).public_key()
    except (KeyError, ValueError, TypeError):
        return None


class _Jwks:
    """The JWKS cache (review C-4): EVERY fetch attempt — success or failure — is timed, at most one fetch runs at a
    time (a lock), and a refresh happens only for a STRING key id not already cached, at most once a minute. A stream of
    forged tokens with random key ids therefore costs at most one fetch per minute, even while the endpoint is down."""

    MIN_REFETCH_SECONDS = 60

    def __init__(self) -> None:
        self._keys: dict[str, rsa.RSAPublicKey] = {}
        self._fetched = 0.0          # the time of the last ATTEMPT (monotonic), successful or not
        self._lock = asyncio.Lock()

    def cached(self) -> dict[str, rsa.RSAPublicKey]:
        return self._keys

    async def keys(self, *, want_kid: str | None = None) -> dict[str, rsa.RSAPublicKey]:
        s = get_settings()
        if not s.ABDM_CALLBACK_JWKS_URL:
            return {}
        if not self._due(want_kid):
            return self._keys
        async with self._lock:
            if not self._due(want_kid):          # another request fetched while this one waited
                return self._keys
            self._fetched = time.monotonic()
            from app.abdm.client import transport
            try:
                # Review round 1 (P-19, data D16 — DONT-DO #C2): ONE deadline over the whole fetch (connect, headers and
                # body); httpx's own timeout is per read, so a dripping endpoint held every callback.
                async with asyncio.timeout(float(s.ABDM_HTTP_TIMEOUT_SECONDS)), httpx.AsyncClient(
                        transport=transport(), timeout=s.ABDM_HTTP_TIMEOUT_SECONDS, follow_redirects=False,
                        trust_env=False) as http:
                    response = await http.get(s.ABDM_CALLBACK_JWKS_URL)
                    data = response.json() if response.status_code == 200 else {}
                found = {jwk["kid"]: key for jwk in (data.get("keys") or []) if isinstance(jwk, dict)
                         and isinstance(jwk.get("kid"), str) and (key := _jwk_key(jwk)) is not None}
            except Exception as exc:
                logger.warning("abdm callback JWKS fetch failed (%s)", type(exc).__name__)
                return self._keys       # keep the last good set; the attempt is still timed
            if found:
                self._keys = found
            return self._keys

    def _due(self, want_kid: str | None) -> bool:
        if not self._fetched:
            return True                                  # never tried yet
        age = time.monotonic() - self._fetched
        if age >= get_settings().ABDM_CERT_CACHE_SECONDS:
            return True
        return want_kid is not None and want_kid not in self._keys and age >= self.MIN_REFETCH_SECONDS


_jwks = _Jwks()


def reset_cache() -> None:
    global _jwks
    _jwks = _Jwks()


class PresenceVerifier:
    async def verify(self, token: str) -> AbdmDropReason | None:
        return None if token else AbdmDropReason.NO_BEARER


class JwtVerifier:
    async def verify(self, token: str) -> AbdmDropReason | None:
        """Review C-5: the header and claims are attacker-controlled. ANY unexpected exception is BAD_TOKEN, logged as
        its class only (never the token)."""
        try:
            return await self._verify(token)
        except Exception as exc:
            logger.error("abdm callback token check failed unexpectedly (%s): BAD_TOKEN", type(exc).__name__)
            return AbdmDropReason.BAD_TOKEN

    async def _verify(self, token: str) -> AbdmDropReason | None:
        s = get_settings()
        if not token:
            return AbdmDropReason.NO_BEARER
        parts = token.split(".")
        if len(parts) != 3:
            return AbdmDropReason.BAD_TOKEN
        try:
            header = json.loads(_b64url(parts[0]))
            claims = json.loads(_b64url(parts[1]))
            signature = _b64url(parts[2])
        except (ValueError, UnicodeDecodeError):
            return AbdmDropReason.BAD_TOKEN
        if not isinstance(header, dict) or not isinstance(claims, dict):
            return AbdmDropReason.BAD_TOKEN
        alg, kid = header.get("alg"), header.get("kid")
        if not isinstance(alg, str) or alg not in ALLOWED_ALGS or (kid is not None and not isinstance(kid, str)):
            return AbdmDropReason.BAD_TOKEN
        signed = f"{parts[0]}.{parts[1]}".encode("ascii")
        static = [load_public_key(k) for k in s.ABDM_CALLBACK_TOKEN_PUBLIC_KEYS]
        jwks = await _jwks.keys()
        verified = self._signed_by(signed, signature, static + self._pick(jwks, kid))
        if not verified and s.ABDM_CALLBACK_JWKS_URL and kid is not None and kid not in jwks:
            # An unknown STRING key id: one refresh, at most once a minute for everyone (review C-4).
            verified = self._signed_by(signed, signature, self._pick(await _jwks.keys(want_kid=kid), kid))
        if not verified:
            return AbdmDropReason.BAD_TOKEN
        if claims.get("iss") != s.ABDM_CALLBACK_TOKEN_ISSUER:
            return AbdmDropReason.TOKEN_WRONG_ISSUER
        aud = claims.get("aud")
        if not (aud == s.ABDM_CALLBACK_TOKEN_AUDIENCE or (isinstance(aud, list) and s.ABDM_CALLBACK_TOKEN_AUDIENCE in aud)):
            return AbdmDropReason.TOKEN_WRONG_AUDIENCE
        now, leeway = time.time(), s.ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS
        exp, nbf, iat = claims.get("exp"), claims.get("nbf"), claims.get("iat")
        if any(isinstance(v, float) and not _number(v) for v in (exp, nbf, iat)):
            return AbdmDropReason.BAD_TOKEN                  # security M-4: NaN / infinity
        if not _number(exp) or now > exp + leeway:
            return AbdmDropReason.TOKEN_EXPIRED
        if nbf is not None and (not _number(nbf) or now + leeway < nbf):
            return AbdmDropReason.TOKEN_EXPIRED
        # Review round 1 (P-13): short-lived tokens only — ``iat`` required, not more than 60 s in the future, and
        # exp − iat at most ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS. (A replay defence across bodies and the
        # artefact-signature binding are B8 must-haves; until then ABDM cannot be enabled outside local/test.)
        if (not _number(iat) or iat > now + IAT_SKEW_SECONDS
                or exp - iat > s.ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS):
            return AbdmDropReason.TOKEN_LIFETIME
        return None

    @staticmethod
    def _pick(keys: dict, kid: str | None) -> list:
        if kid is not None:
            return [keys[kid]] if kid in keys else []
        return list(keys.values())

    @staticmethod
    def _signed_by(signed: bytes, signature: bytes, keys: list) -> bool:
        for key in keys:
            try:
                key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
                return True
            except (InvalidSignature, ValueError):
                continue
        return False


def verifier() -> CallbackTokenVerifier:
    return JwtVerifier() if get_settings().ABDM_CALLBACK_TOKEN_VERIFY == "JWT" else PresenceVerifier()
