"""Shared helpers for plan 06 tests (the ABDM connector, tested against the FAKE gateway only)."""

from __future__ import annotations

import uuid

from sqlalchemy import text

from app.security import crypto

HFR_A = "IN2910000001"
HFR_B = "IN2910000002"
ABHA_NUMBER = "91-2345-6789-0123"
ABHA_DIGITS = "91234567890123"
ABHA_ADDRESS = "meena.test@sbx"


def protected(value: str, purpose: str) -> dict:
    """(digest, encrypted) for SQL inserts in tests, with the current keys' fingerprints."""
    from app.security import contacts
    hf, ef = contacts.current_fingerprints()
    return {"digest": crypto.lookup_digest(value, purpose=purpose), "encrypted": crypto.encrypt(value),
            "hf": hf, "ef": ef}


async def lab_with_hfr(owner_conn, member_id, hfr: str = HFR_A) -> None:
    await owner_conn.execute(text("UPDATE members SET hfr_id = :h WHERE id = :m"), {"h": hfr, "m": member_id})


async def insert_request(conn, *, op: str = "LINK_CARE_CONTEXT", status: str = "QUEUED", facility: str | None = HFR_A,
                         body: str | None = '{"x": 1}', **cols) -> uuid.UUID:
    from app.security import contacts
    hf, ef = contacts.current_fingerprints()
    rid = uuid.uuid4()
    values = {"id": rid, "op": op, "status": status, "facility_id": facility,
              "body_encrypted": crypto.encrypt(body) if body is not None else None,
              "body_sha256": "0" * 64 if body is not None else None,
              "hmac_key_fp": hf if body is not None else None, "enc_key_fp": ef if body is not None else None, **cols}
    names = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    await conn.execute(text(f"INSERT INTO abdm_requests ({names}) VALUES ({params})"), values)
    return rid


async def insert_callback(conn, *, kind: str = "ON_CARECONTEXT", status: str = "PENDING", body: str | None = "{}",
                          drop_reason: str | None = None, **cols) -> uuid.UUID:
    from app.security import contacts
    hf, ef = contacts.current_fingerprints()
    cid = uuid.uuid4()
    values = {"id": cid, "request_id": str(uuid.uuid4()), "kind": kind, "status": status, "drop_reason": drop_reason,
              "bearer_present": True, "facility_header": HFR_A,
              "body_encrypted": crypto.encrypt(body) if body is not None else None,
              "body_sha256": "0" * 64 if body is not None else None,
              "hmac_key_fp": hf if body is not None else None, "enc_key_fp": ef if body is not None else None, **cols}
    names = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    await conn.execute(text(f"INSERT INTO abdm_callbacks ({names}) VALUES ({params})"), values)
    return cid
