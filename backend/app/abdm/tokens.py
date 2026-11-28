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

import base64
import json
import time
from typing import Protocol

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.abdm.models import AbdmDropReason
from app.config import get_settings

ALLOWED_ALGS = frozenset({"RS256"})


class CallbackTokenVerifier(Protocol):
    async def verify(self, token: str) -> AbdmDropReason | None:
        """None when the token is acceptable, else the drop reason."""


def load_public_key(value: str) -> rsa.RSAPublicKey:
    try:
        key = serialization.load_der_public_key(base64.b64decode("".join(value.split()), validate=True))
    except Exception as exc:
        raise ValueError("not an RSA public key") from exc
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("not an RSA public key")
    return key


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
    def __init__(self) -> None:
        self._keys: dict[str | None, rsa.RSAPublicKey] = {}
        self._fetched = 0.0

    async def keys(self, *, refresh: bool = False) -> dict[str | None, rsa.RSAPublicKey]:
        s = get_settings()
        if not s.ABDM_CALLBACK_JWKS_URL:
            return {}
        age = time.monotonic() - self._fetched
        if self._fetched and age < s.ABDM_CERT_CACHE_SECONDS and not (refresh and age > 60):
            return self._keys
        from app.abdm.client import transport
        try:
            async with httpx.AsyncClient(transport=transport(), timeout=s.ABDM_HTTP_TIMEOUT_SECONDS,
                                         follow_redirects=False) as http:
                data = (await http.get(s.ABDM_CALLBACK_JWKS_URL)).json()
            found = {jwk.get("kid"): key for jwk in data.get("keys", []) if (key := _jwk_key(jwk)) is not None}
        except (httpx.HTTPError, ValueError, AttributeError):
            return self._keys           # keep the last good set (fail closed when empty)
        self._keys, self._fetched = found, time.monotonic()
        return self._keys


_jwks = _Jwks()


def reset_cache() -> None:
    global _jwks
    _jwks = _Jwks()


class PresenceVerifier:
    async def verify(self, token: str) -> AbdmDropReason | None:
        return None if token else AbdmDropReason.NO_BEARER


class JwtVerifier:
    async def verify(self, token: str) -> AbdmDropReason | None:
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
        if not isinstance(header, dict) or not isinstance(claims, dict) or header.get("alg") not in ALLOWED_ALGS:
            return AbdmDropReason.BAD_TOKEN
        signed = f"{parts[0]}.{parts[1]}".encode("ascii")
        kid = header.get("kid")
        static = [load_public_key(k) for k in s.ABDM_CALLBACK_TOKEN_PUBLIC_KEYS]
        verified = self._signed_by(signed, signature, static + self._pick(await _jwks.keys(), kid))
        if not verified and s.ABDM_CALLBACK_JWKS_URL:      # an unknown key: refresh the JWKS once (rate-limited)
            verified = self._signed_by(signed, signature, self._pick(await _jwks.keys(refresh=True), kid))
        if not verified:
            return AbdmDropReason.BAD_TOKEN
        if claims.get("iss") != s.ABDM_CALLBACK_TOKEN_ISSUER:
            return AbdmDropReason.TOKEN_WRONG_ISSUER
        aud = claims.get("aud")
        if not (aud == s.ABDM_CALLBACK_TOKEN_AUDIENCE or (isinstance(aud, list) and s.ABDM_CALLBACK_TOKEN_AUDIENCE in aud)):
            return AbdmDropReason.TOKEN_WRONG_AUDIENCE
        now, leeway = time.time(), s.ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS
        exp, nbf = claims.get("exp"), claims.get("nbf")
        if not isinstance(exp, (int, float)) or isinstance(exp, bool) or now > exp + leeway:
            return AbdmDropReason.TOKEN_EXPIRED
        if nbf is not None and (not isinstance(nbf, (int, float)) or now + leeway < nbf):
            return AbdmDropReason.TOKEN_EXPIRED
        return None

    @staticmethod
    def _pick(keys: dict, kid) -> list:
        if kid is not None and kid in keys:
            return [keys[kid]]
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
