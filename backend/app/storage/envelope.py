"""Envelope encryption for report files (ruling R4B-2): the storage never holds a readable PDF.

★ ONE DATA KEY PER FILE (256 random bits). The PDF is encrypted with AES-256-GCM in segments of ``SEGMENT`` bytes so a
  download can be streamed AND verified piece by piece (no byte reaches the reader before its segment's tag checked):
      object = MAGIC (5) ‖ nonce prefix (7) ‖ segment₀ ‖ segment₁ ‖ … ‖ segmentₙ        (each segment = ciphertext ‖ tag)
      nonce  = prefix ‖ counter (4 bytes, big-endian) ‖ last-flag (1 byte)                (the "STREAM" construction)
      AAD    = "onrf1:" ‖ file id                                                         (binds the object to its row)
  A flipped byte, a dropped or reordered segment, a truncated end or an object copied onto another row all fail
  (``IntegrityError``).
★ THE DATA KEY IS WRAPPED with Fernet under ``PII_ENCRYPTION_KEY`` (``crypto.encrypt``) and stored on the row with the
  key fingerprints, so ``rotate-pii-keys`` re-wraps it (``report_files.data_key_encrypted``) — objects are never
  rewritten by a key rotation.
★ SSE (server-side encryption) was not chosen: it needs a KMS in MinIO and gives whoever holds storage credentials the
  plaintext.
"""

from __future__ import annotations

import base64
import hashlib
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.security import crypto
from app.storage import s3

MAGIC = b"ONRF1"
PREFIX = 7
SEGMENT = 64 * 1024
TAG = 16
_HEADER = len(MAGIC) + PREFIX


class IntegrityError(Exception):
    """The stored object is not the file this row describes (damaged, truncated, reordered or swapped)."""


@dataclass(frozen=True)
class Stored:
    object_key: str
    wrapped_key: str
    size_bytes: int
    sha256: str


def object_key(file_id: uuid.UUID) -> str:
    """No order, patient or lab in the key: the storage's own listing reveals nothing."""
    return f"report-files/{file_id}"


def _aad(file_id: uuid.UUID) -> bytes:
    return b"onrf1:" + file_id.bytes


def _nonce(prefix: bytes, counter: int, last: bool) -> bytes:
    return prefix + counter.to_bytes(4, "big") + (b"\x01" if last else b"\x00")


def ciphertext_length(plaintext_length: int) -> int:
    segments = max(1, -(-plaintext_length // SEGMENT))
    return _HEADER + plaintext_length + segments * TAG


def encrypt(file_id: uuid.UUID, plaintext: bytes) -> tuple[bytes, str]:
    """``(object bytes, wrapped data key)``."""
    key = AESGCM.generate_key(bit_length=256)
    aead, prefix, aad = AESGCM(key), os.urandom(PREFIX), _aad(file_id)
    pieces = [plaintext[i:i + SEGMENT] for i in range(0, len(plaintext), SEGMENT)] or [b""]
    out = [MAGIC, prefix]
    for counter, piece in enumerate(pieces):
        out.append(aead.encrypt(_nonce(prefix, counter, counter == len(pieces) - 1), piece, aad))
    return b"".join(out), crypto.encrypt(base64.b64encode(key).decode("ascii"))


async def store(file_id: uuid.UUID, plaintext: bytes) -> Stored:
    """Encrypt and PUT. The caller writes the row (with the wrapped key) after this succeeds."""
    blob, wrapped = encrypt(file_id, plaintext)
    key = object_key(file_id)
    await s3.client().put(key, blob)
    return Stored(object_key=key, wrapped_key=wrapped, size_bytes=len(plaintext),
                  sha256=hashlib.sha256(plaintext).hexdigest())


async def decrypt_chunks(file_id: uuid.UUID, chunks: AsyncIterator[bytes], wrapped_key: str) -> AsyncIterator[bytes]:
    """Yield plaintext segment by segment; each is verified before it is yielded."""
    try:
        key = base64.b64decode(crypto.decrypt(wrapped_key))
    except (crypto.DecryptionError, ValueError):
        raise IntegrityError("the file's key cannot be read") from None
    aead, aad = AESGCM(key), _aad(file_id)
    buffer, prefix, counter = b"", None, 0
    whole = SEGMENT + TAG
    async for chunk in chunks:
        buffer += chunk
        if prefix is None:
            if len(buffer) < _HEADER:
                continue
            if buffer[:len(MAGIC)] != MAGIC:
                raise IntegrityError("not an order-network report object")
            prefix, buffer = buffer[len(MAGIC):_HEADER], buffer[_HEADER:]
        while len(buffer) > whole:  # strictly more: a full final segment is only known to be final at the end
            piece, buffer = buffer[:whole], buffer[whole:]
            yield _open(aead, prefix, counter, False, piece, aad)
            counter += 1
    if prefix is None or len(buffer) < TAG:
        raise IntegrityError("the object is truncated")
    yield _open(aead, prefix, counter, True, buffer, aad)


def _open(aead: AESGCM, prefix: bytes, counter: int, last: bool, piece: bytes, aad: bytes) -> bytes:
    try:
        return aead.decrypt(_nonce(prefix, counter, last), piece, aad)
    except InvalidTag:
        raise IntegrityError("a segment failed its check") from None


async def open_stream(file_id: uuid.UUID, key: str, wrapped_key: str) -> AsyncIterator[bytes]:
    """GET the object and yield the verified plaintext. Uses NO database session (the stream runs after the request's
    session closed — carry-forward): everything it needs is passed in as plain values."""
    async with s3.client().stream(key) as chunks:
        async for piece in decrypt_chunks(file_id, chunks, wrapped_key):
            yield piece
