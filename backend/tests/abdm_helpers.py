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


# --------------------------------------------------------------------------- the fake gateway, wired into a test
import pytest_asyncio  # noqa: E402

FAKE_BASE = "http://fake-abdm.test"
FAKE_SECRET = "fake-client-secret-for-tests"


class FakeGateway:
    """The fake gateway as a test sees it: its recorded state, a control client and our app it calls back."""

    def __init__(self, state, control, our_app):
        self.state, self.control, self.our_app = state, control, our_app

    def received(self, op=None):
        return [r for r in self.state.requests if op is None or r.op == op]


@pytest_asyncio.fixture
async def fake_gateway(monkeypatch):
    """ABDM switched ON against the fake gateway (no network): our outgoing calls reach the fake through an in-process
    transport, and the fake posts its callbacks to our app in-process too."""
    import httpx
    from pydantic import SecretStr

    from app.abdm import client as abdm_client
    from app.config import get_settings
    from app.main import create_app
    from tests.fake_abdm.app import make_fake
    from tests.fake_abdm.state import FakeState
    settings = get_settings()
    for name, value in (("ABDM_ENABLED", True), ("ABDM_CLIENT_ID", "fake-client"),
                        ("ABDM_CLIENT_SECRET", SecretStr(FAKE_SECRET)), ("ABDM_GATEWAY_BASE_URL", FAKE_BASE),
                        ("ABDM_ABHA_BASE_URL", FAKE_BASE),
                        ("ABDM_CALLBACK_PUBLIC_BASE_URL", "http://ours.test/abdm"), ("ABDM_LINK_QUIET_MINUTES", 0)):
        monkeypatch.setattr(settings, name, value)
    state = FakeState()
    for name, value in (("ABDM_CALLBACK_TOKEN_VERIFY", "JWT"), ("ABDM_CALLBACK_TOKEN_ISSUER", state.token_issuer),
                        ("ABDM_CALLBACK_TOKEN_AUDIENCE", state.token_audience),
                        ("ABDM_CALLBACK_TOKEN_PUBLIC_KEYS", [state.callback_public_key_b64()]),
                        ("ABDM_CALLBACK_JWKS_URL", None)):
        monkeypatch.setattr(settings, name, value)
    from app.abdm import tokens
    tokens.reset_cache()
    our_app = create_app()
    fake_app = make_fake(state, our_app=our_app)
    abdm_client.set_transport_for_tests(httpx.ASGITransport(app=fake_app))
    abdm_client.reset_for_tests()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_app), base_url=FAKE_BASE) as control:
        yield FakeGateway(state, control, our_app)
    abdm_client.set_transport_for_tests(None)
    abdm_client.reset_for_tests()


async def drain(passes: int = 50) -> None:
    """Run the ABDM loop's passes (and the outbox) until nothing is left to do."""
    import app.outbox.handlers  # noqa: F401
    from app.abdm import worker
    from app.outbox.worker import run_once
    for _ in range(passes):
        handled = await run_once()
        for p in worker.PASSES:
            handled += await p()
        if not handled:
            return


async def ledger(owner_conn, op: str | None = None) -> list:
    sql = "SELECT * FROM abdm_requests" + (" WHERE op = :op" if op else "") + " ORDER BY seq"
    return list((await owner_conn.execute(text(sql), {"op": op} if op else {})).mappings())


async def move_ledger_due(owner_conn) -> None:
    """Make every waiting ledger row and host pause due NOW (the rows' own clock moved into the past)."""
    await owner_conn.execute(text("UPDATE abdm_requests SET available_at = now() - interval '1 second' "
                                  "WHERE status IN ('QUEUED', 'SENDING')"))
    await owner_conn.execute(text("UPDATE abdm_host_pauses SET paused_until = now() - interval '1 second'"))


def all_routes(app) -> list:
    """Every route, including those of nested routers (FastAPI 0.165 nests included routers — DONT-DO #14)."""
    out = []
    for entry in app.routes:
        out.extend(getattr(getattr(entry, "original_router", None), "routes", None) or [entry])
    return out
