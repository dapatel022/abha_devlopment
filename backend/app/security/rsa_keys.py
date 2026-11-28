"""RSA public keys given as base64 DER SubjectPublicKeyInfo (plan 06: ABDM's callback-token keys). Here, not in
``app.abdm``, so the settings check can parse them without importing the connector (P6-1 isolation scan)."""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def load_public_key(value: str) -> rsa.RSAPublicKey:
    try:
        key = serialization.load_der_public_key(base64.b64decode("".join(value.split()), validate=True))
    except Exception as exc:
        raise ValueError("not an RSA public key") from exc
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("not an RSA public key")
    return key
