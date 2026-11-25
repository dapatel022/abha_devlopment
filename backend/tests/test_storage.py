"""Plan 04B task 1: object storage for report files — the S3 client (AWS SigV4 over httpx) against the REAL local MinIO,
and client-side envelope encryption (ruling R4B-2): what MinIO holds is never the PDF."""

from __future__ import annotations

import uuid

import httpx
import pytest

PDF = b"%PDF-1.7\n" + b"1 0 obj << /Type /Catalog >> endobj\n" * 5000 + b"\x00\x01binary\xff" + b"\n%%EOF\n"


def test_sigv4_matches_the_aws_example():
    """AWS's published example (S3 'GET Object' with a Range header, sig-v4-header-based-auth)."""
    from app.storage.s3 import authorization_header

    header = authorization_header(
        method="GET", host="examplebucket.s3.amazonaws.com", path="/test.txt", query="",
        headers={"range": "bytes=0-9"},
        payload_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        amz_date="20130524T000000Z", access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", region="us-east-1")
    assert header == ("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request,"
                      "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date,"
                      "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")


async def _raw_object(key: str) -> bytes:
    from app.storage import s3
    return await s3.client().get(key)


async def test_round_trip_through_minio_is_ciphertext_at_rest():
    from app.storage import envelope, s3
    file_id = uuid.uuid4()
    stored = await envelope.store(file_id, PDF)
    raw = await _raw_object(stored.object_key)
    # What MinIO holds is NOT the PDF: no magic bytes, no plaintext fragment, longer by the header and the tags.
    assert not raw.startswith(b"%PDF") and b"/Type /Catalog" not in raw and b"%%EOF" not in raw
    assert raw.startswith(envelope.MAGIC) and len(raw) == envelope.ciphertext_length(len(PDF))
    assert stored.size_bytes == len(PDF) and stored.object_key == f"report-files/{file_id}"
    chunks = [c async for c in envelope.open_stream(file_id, stored.object_key, stored.wrapped_key)]
    assert b"".join(chunks) == PDF and len(chunks) > 1   # streamed in segments, each verified before it is yielded
    assert stored.wrapped_key.startswith("gAAAA")       # the data key is wrapped with Fernet (PII_ENCRYPTION_KEY)
    assert s3.client().bucket.endswith("-test")


@pytest.mark.parametrize("damage", ["flip", "truncate", "drop_last_segment", "swap_segments"])
async def test_tampered_or_truncated_object_is_refused(damage):
    from app.storage import envelope, s3
    file_id = uuid.uuid4()
    stored = await envelope.store(file_id, PDF)
    raw = bytearray(await _raw_object(stored.object_key))
    seg = envelope.SEGMENT + envelope.TAG
    head = len(envelope.MAGIC) + envelope.PREFIX
    if damage == "flip":
        raw[head + 100] ^= 0x01
    elif damage == "truncate":
        raw = raw[:-5]
    elif damage == "drop_last_segment":
        raw = raw[:head + seg * ((len(raw) - head) // seg)]
    else:
        raw = raw[:head] + raw[head + seg:head + 2 * seg] + raw[head:head + seg] + raw[head + 2 * seg:]
    damaged = f"report-files/{uuid.uuid4()}"   # objects are create-only (round 1, M-3): the damage goes to a new key
    await s3.client().put(damaged, bytes(raw))
    with pytest.raises(envelope.IntegrityError):
        _ = [c async for c in envelope.open_stream(file_id, damaged, stored.wrapped_key)]


async def test_an_object_cannot_be_read_as_another_file():
    from app.storage import envelope
    file_id, other = uuid.uuid4(), uuid.uuid4()
    stored = await envelope.store(file_id, PDF)
    with pytest.raises(envelope.IntegrityError):
        _ = [c async for c in envelope.open_stream(other, stored.object_key, stored.wrapped_key)]


async def test_anonymous_read_and_listing_are_refused():
    from app.config import get_settings
    from app.storage import envelope, s3
    stored = await envelope.store(uuid.uuid4(), PDF)
    s = get_settings()
    async with httpx.AsyncClient() as c:
        assert (await c.get(f"{s.STORAGE_ENDPOINT_URL}/{s.STORAGE_BUCKET}/{stored.object_key}")).status_code == 403
        assert (await c.get(f"{s.STORAGE_ENDPOINT_URL}/{s.STORAGE_BUCKET}")).status_code == 403
    # The suite's own (restricted) user is not the root user: it cannot list the bucket's contents, it cannot read or
    # write the SERVICE's bucket, and the bucket list it may see does not include that bucket.
    me = s3.client()
    assert (await me.probe("GET", f"/{s.STORAGE_BUCKET}"))[0] == 403
    assert (await me.probe("GET", f"/order-network-reports/{stored.object_key}"))[0] == 403
    status, listing = await me.probe("GET", "/")
    assert status in (200, 403) and b"<Name>order-network-reports</Name>" not in listing


async def test_a_missing_object_is_a_storage_error_without_the_url():
    from app.storage import s3
    with pytest.raises(s3.StorageError) as caught:
        await s3.client().get(f"report-files/{uuid.uuid4()}")
    assert "127.0.0.1" not in str(caught.value) and "report-files" not in str(caught.value)
    assert caught.value.status == 404


def test_service_env_refuses_minio_root_credentials(tmp_path):
    from app.config import ForbiddenServiceSecretError, Settings
    env = tmp_path / ".env"
    env.write_text("MINIO_ROOT_PASSWORD=x\n")
    with pytest.raises(ForbiddenServiceSecretError) as caught:
        Settings(_env_file=env)
    assert "MINIO_ROOT_PASSWORD" in str(caught.value) and "=x" not in str(caught.value)


async def test_the_storage_user_cannot_overwrite_an_object():
    """Security review M-3: PUT is conditional (If-None-Match: *) — a bug or a stolen service key cannot replace a
    stored report."""
    from app.storage import s3
    key = f"report-files/{uuid.uuid4()}"
    await s3.client().put(key, b"original")
    with pytest.raises(s3.StorageError) as caught:
        await s3.client().put(key, b"overwritten")
    assert caught.value.status == 412
    assert await s3.client().get(key) == b"original"
