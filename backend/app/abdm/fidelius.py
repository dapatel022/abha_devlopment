"""Fidelius-compatible transfer encryption (research §2.6; P6-20, P6-22).

The scheme, as ABDM documents it: ECDH on Curve25519 with a FRESH key pair and a fresh 32-byte nonce per transfer; XOR
the two nonces — the first 20 bytes are the HKDF salt, the last 12 the AES-GCM IV; the session key is HKDF-SHA256 over
the shared secret's x coordinate, empty info, 32 bytes; AES-256-GCM with no additional data and the 16-byte tag
appended; base64. Public keys travel base64 in X.509 SubjectPublicKeyInfo form.

★ PROVEN ONLY AGAINST THE STANDARDS, NOT AGAINST fidelius-cli (ledger Ruling G0-2 / A5-1): the reference tool may use
  BouncyCastle's Weierstrass encoding of curve25519 (research §4.5), in which case these keys will not interoperate with
  a real HIU. Part B (B5) decides; ``FIDELIUS_BACKEND=cli`` is the fallback.
★ A private key lives in memory only: never serialised, never in a repr, never logged.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import subprocess

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import get_settings

NONCE_BYTES = 32


class KeyMaterial:
    """Our side of one transfer. ``__slots__`` and no ``__dict__``: the private key cannot be dumped by accident."""
    __slots__ = ("_private", "nonce_b64", "public_key_b64")

    def __init__(self, private: X25519PrivateKey, nonce: bytes) -> None:
        if len(nonce) != NONCE_BYTES:
            raise ValueError("a Fidelius nonce is 32 bytes")
        self._private = private
        self.nonce_b64 = base64.b64encode(nonce).decode()
        self.public_key_b64 = base64.b64encode(private.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()

    @classmethod
    def from_private_bytes(cls, raw: bytes, nonce: bytes) -> KeyMaterial:
        """Tests only: a fixed key (known-answer vectors)."""
        return cls(X25519PrivateKey.from_private_bytes(raw), nonce)

    def __repr__(self) -> str:
        return f"KeyMaterial(public_key_b64={self.public_key_b64!r}, nonce_b64={self.nonce_b64!r})"

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("KeyMaterial is never serialised")


def generate_key_material() -> KeyMaterial:
    return KeyMaterial(X25519PrivateKey.generate(), secrets.token_bytes(NONCE_BYTES))


def _peer_public(peer_public_key_b64: str) -> X25519PublicKey:
    try:
        raw = base64.b64decode(peer_public_key_b64, validate=True)
        if len(raw) == 32:
            return X25519PublicKey.from_public_bytes(raw)
        key = serialization.load_der_public_key(raw)
    except Exception as exc:
        raise ValueError("not a Curve25519 public key") from exc
    if not isinstance(key, X25519PublicKey):
        raise ValueError("not a Curve25519 public key")
    return key


def _key_and_iv(ours: KeyMaterial, peer_public_key_b64: str, peer_nonce_b64: str) -> tuple[bytes, bytes]:
    peer_nonce = base64.b64decode(peer_nonce_b64)
    own_nonce = base64.b64decode(ours.nonce_b64)
    if len(peer_nonce) != NONCE_BYTES:
        raise ValueError("a Fidelius nonce is 32 bytes")
    xored = bytes(a ^ b for a, b in zip(own_nonce, peer_nonce, strict=True))
    shared = ours._private.exchange(_peer_public(peer_public_key_b64))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=xored[:20], info=b"").derive(shared)
    return key, xored[-12:]


def _cli(mode: str, data: str, ours: KeyMaterial, peer_public_key_b64: str, peer_nonce_b64: str) -> str:
    """``FIDELIUS_BACKEND=cli``: the pinned fidelius-cli jar, arguments only (never a shell), 10 s timeout.
    UNVERIFIED (the jar was not available, ledger Ruling A5-2): the argument order follows fidelius-cli's README as
    remembered, and the private key must be handed to it — B5 confirms or replaces this before it is used."""
    private = base64.b64encode(ours._private.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode()
    args = ["java", "-jar", get_settings().FIDELIUS_CLI_JAR, mode, data, ours.nonce_b64, peer_nonce_b64, private,
            peer_public_key_b64]
    done = subprocess.run(args, capture_output=True, text=True, timeout=10, check=False)
    if done.returncode != 0:
        raise ValueError("fidelius-cli failed")
    return done.stdout.strip()


def encrypt(plaintext: bytes, *, ours: KeyMaterial, peer_public_key_b64: str, peer_nonce_b64: str) -> str:
    if get_settings().FIDELIUS_BACKEND == "cli":
        return _cli("e", base64.b64encode(plaintext).decode(), ours, peer_public_key_b64, peer_nonce_b64)
    key, iv = _key_and_iv(ours, peer_public_key_b64, peer_nonce_b64)
    return base64.b64encode(AESGCM(key).encrypt(iv, plaintext, None)).decode()


def decrypt(ciphertext_b64: str, *, ours: KeyMaterial, peer_public_key_b64: str, peer_nonce_b64: str) -> bytes:
    if get_settings().FIDELIUS_BACKEND == "cli":
        return base64.b64decode(_cli("d", ciphertext_b64, ours, peer_public_key_b64, peer_nonce_b64))
    key, iv = _key_and_iv(ours, peer_public_key_b64, peer_nonce_b64)
    return AESGCM(key).decrypt(iv, base64.b64decode(ciphertext_b64), None)


def checksum(plaintext: bytes) -> str:
    """MD5 of the plaintext (research §2.4), lower-case hex — the encoding is UNCONFIRMED (ledger Ruling A5-3; B5)."""
    return hashlib.md5(plaintext).hexdigest()


def paginate(entries: list[bytes], max_page_bytes: int) -> list[list[bytes]]:
    """Greedy pages of at most ``max_page_bytes`` of (encrypted) content; an entry larger than the limit gets a page of
    its own (the transfer logs its size class)."""
    pages: list[list[bytes]] = []
    current: list[bytes] = []
    size = 0
    for entry in entries:
        if current and size + len(entry) > max_page_bytes:
            pages.append(current)
            current, size = [], 0
        current.append(entry)
        size += len(entry)
        if size > max_page_bytes:
            pages.append(current)
            current, size = [], 0
    if current:
        pages.append(current)
    return pages
