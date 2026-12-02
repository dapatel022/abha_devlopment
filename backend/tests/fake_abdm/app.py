"""The fake gateway as a FastAPI app (P6 "one table, one set of fixtures"): it answers every op in
``app.abdm.operations.SPECS`` and posts fixture-shaped callbacks back to our ``CALLBACK_PATHS``.

Controls under ``/_control/``: error-next, answer-next, chaos, release, bridge-services, consent/{grant|revoke|expire},
hi-request, discover, link-init, link-confirm, callback (raw), state.
"""

from __future__ import annotations

import base64
import copy
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from app.abdm.headers import format_timestamp
from app.abdm.operations import CALLBACK_PATHS, SPECS, CallbackKind, Op
from tests.fake_abdm.state import FakeRequest, FakeState

FIXTURES = Path(__file__).with_name("fixtures")
_HEADERS = ("REQUEST-ID", "TIMESTAMP", "X-CM-ID", "Authorization", "X-HIP-ID", "X-HIU-ID", "X-LINK-TOKEN", "X-token",
            "T-token")
_BY_ROUTE = {(spec.method, spec.path): op for op, spec in SPECS.items()}
_ANSWERS = {Op.GENERATE_LINK_TOKEN: ("on_generate_token", CallbackKind.ON_GENERATE_TOKEN),
            Op.LINK_CARE_CONTEXT: ("on_carecontext", CallbackKind.ON_CARECONTEXT),
            Op.CONTEXT_NOTIFY: ("context_on_notify", CallbackKind.CONTEXT_ON_NOTIFY),
            Op.SMS_NOTIFY: ("sms_on_notify", CallbackKind.SMS_ON_NOTIFY)}


def fixture(name: str) -> dict:
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    data.pop("_source", None)
    return data


def _now() -> str:
    return format_timestamp(datetime.now(timezone.utc))


def _decrypt(state: FakeState, value: str, kind: str = "abha") -> str:
    key = state.abha_key if kind == "abha" else state.phr_key
    return key.decrypt(base64.b64decode(value),
                       padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None)).decode()


def make_fake(state: FakeState, *, our_app=None, our_base_url: str | None = None) -> FastAPI:
    app = FastAPI(title="FAKE ABDM (tests only)")
    mount = "/abdm"

    def _client() -> httpx.AsyncClient:
        if our_app is not None:
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=our_app), base_url="http://ours.test" + mount)
        return httpx.AsyncClient(base_url=our_base_url.rstrip("/"), timeout=10)

    async def post_to_us(kind: CallbackKind, body: dict | bytes, *, hip: str | None, request_id: str | None = None,
                         bearer: bool | None = None, raw_headers: dict | None = None) -> int:
        headers = {"REQUEST-ID": request_id or str(uuid.uuid4()), "TIMESTAMP": _now(), "X-CM-ID": "sbx",
                   "Content-Type": "application/json"}
        hip = state.foreign_hip or hip
        if hip:
            headers["X-HIP-ID"] = hip
        if bearer if bearer is not None else not state.drop_bearer:
            headers["Authorization"] = "Bearer " + state.callback_token()
        headers.update(raw_headers or {})
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        path = CALLBACK_PATHS[kind]
        if state.hold:
            state.held.append((path, headers, content))
            return 0
        status = 0
        async with _client() as c:
            for _ in range(1 + state.duplicate):
                try:
                    r = await c.post(path, content=content, headers=headers)
                    status = r.status_code
                except httpx.HTTPError:
                    status = -1
                state.callbacks_sent.append((path, dict(headers), json.loads(content) if not isinstance(body, bytes)
                                             else {}, status))
        return status

    def _record(request: Request, op: str, body: Any) -> FakeRequest:
        headers = {name: request.headers[name] for name in _HEADERS if name in request.headers}
        entry = FakeRequest(op=op, method=request.method, path=request.url.path, headers=headers, body=body)
        state.requests.append(entry)
        return entry

    @app.get("/_test/jwks")
    async def jwks():
        state.jwks_fetches += 1
        if state.jwks_down:
            return JSONResponse({"error": "down"}, 503)
        return state.jwks()

    @app.get("/_test/callback-key")
    async def callback_key():
        """For the live check: the TEST public key our API is configured with (no secret)."""
        return {"public_key": state.callback_public_key_b64(), "issuer": state.token_issuer,
                "audience": state.token_audience,
                # review round 2 (Q-14): the TEST key the fake signs consent artefacts with
                "consent_public_key": state.consent_public_key_b64()}

    @app.get("/health")
    async def health():
        return {"status": "ok", "fake": True}

    # ------------------------------------------------------------------------------------------------ controls
    @app.post("/_control/error-next")
    async def error_next(body: dict):
        state.error_next.setdefault(body["op"], []).extend(
            [(int(body["http_status"]), body.get("code"))] * int(body.get("times", 1)))
        return {"ok": True}

    @app.post("/_control/answer-next")
    async def answer_next(body: dict):
        state.answer_next.setdefault(body["op"], []).extend([body["answer"]] * int(body.get("times", 1)))
        return {"ok": True}

    @app.post("/_control/chaos")
    async def chaos(body: dict):
        for name in ("duplicate", "reorder", "foreign_hip", "drop_bearer", "hold"):
            if name in body:
                setattr(state, name, body[name])
        return {"ok": True}

    @app.post("/_control/release")
    async def release(body: dict | None = None):
        held, state.held, state.hold = state.held, [], False
        if (body or {}).get("reverse", state.reorder):
            held.reverse()
        statuses = []
        async with _client() as c:
            for path, headers, content in held:
                r = await c.post(path, content=content, headers=headers)
                statuses.append(r.status_code)
                state.callbacks_sent.append((path, headers, json.loads(content), r.status_code))
        return {"released": len(held), "statuses": statuses}

    @app.post("/_control/bridge-services")
    async def set_bridge_services(body: dict):
        state.bridge_services = list(body.get("services", []))
        return {"ok": True}

    @app.post("/_control/callback")
    async def raw_callback(body: dict):
        """Post an arbitrary (possibly malformed) callback: {kind, body | raw, hip, request_id, bearer}."""
        content = body["raw"].encode() if "raw" in body else body["body"]
        status = await post_to_us(CallbackKind(body["kind"]), content, hip=body.get("hip"),
                                  request_id=body.get("request_id"), bearer=body.get("bearer", True))
        return {"status": status}

    @app.post("/_control/consent/{action}")
    async def consent(action: str, body: dict):
        status_ = {"grant": "GRANTED", "revoke": "REVOKED", "expire": "EXPIRED"}[action]
        data = fixture("consent_hip_notify")
        n = data["notification"]
        n["status"], n["consentId"] = status_, body["consent_id"]
        if status_ == "GRANTED":
            d = n["consentDetail"]
            now = datetime.now(timezone.utc)
            d["consentId"], d["createdAt"] = body["consent_id"], _now()
            d["patient"]["id"] = body.get("patient", "meena.test@sbx")
            d["careContexts"] = [{"patientReference": c.get("patient_reference", "RHXPATIENTREF"),
                                  "careContextReference": c["reference"]} for c in body.get("care_contexts", [])]
            d["hip"].update(id=body.get("artefact_hip_id", body["hip_id"]), name="Fake HIP")
            d["hiu"].update(id=body.get("hiu_id", "FAKE-HIU-1"), name="Fake HIU")
            d["requester"]["name"] = "Dr Fake Requester"
            d["hiTypes"] = body.get("hi_types", ["DiagnosticReport"])
            d["permission"]["dateRange"] = {"from": body.get("date_from", format_timestamp(now - timedelta(days=365))),
                                            "to": body.get("date_to", format_timestamp(now + timedelta(days=1)))}
            d["permission"]["dataEraseAt"] = body.get("erase_at", format_timestamp(now + timedelta(days=30)))
            if "frequency" in body:
                d["permission"]["frequency"] = body["frequency"]
            if "detail_status" in body:                     # Q-18 probe: a status INSIDE the signed detail
                d["status"] = body["detail_status"]
            n["signature"] = state.sign_consent(d)
            if body.get("tamper_after_signing"):          # round 3 (T-2): one signed field changed after signing
                d["requester"]["name"] = "Dr Changed After Signing"
            # Review round 2 (Q-18) probes: an envelope that disagrees with the SIGNED detail it carries.
            if "outer_consent_id" in body:
                n["consentId"] = body["outer_consent_id"]
            if "outer_care_contexts" in body:
                n["careContexts"] = [{"patientReference": c.get("patient_reference", "RHXPATIENTREF"),
                                      "careContextReference": c["reference"]} for c in body["outer_care_contexts"]]
        else:
            n.pop("consentDetail", None)
            n.pop("signature", None)
        status = await post_to_us(CallbackKind.CONSENT_HIP_NOTIFY, data, hip=body["hip_id"],
                                  request_id=body.get("request_id"))
        return {"status": status}

    @app.post("/_control/hi-request")
    async def hi_request(body: dict):
        from tests.fake_abdm.hiu import FakeHiu
        if state.hiu is None:
            state.hiu = FakeHiu(push_url=state.hiu_push_url)
        data = fixture("hi_request")
        data["transactionId"] = body.get("transaction_id") or str(uuid.uuid4())
        h = data["hiRequest"]
        h["consent"]["id"] = body["consent_id"]
        h["dateRange"] = {"from": body["date_from"], "to": body["date_to"]}
        h["dataPushUrl"] = body.get("push_url", state.hiu.push_url)
        km = state.hiu.new_key_material(data["transactionId"])
        h["keyMaterial"]["dhPublicKey"]["keyValue"] = body.get("key_value", km["public_key"])
        h["keyMaterial"]["dhPublicKey"]["expiry"] = body.get(
            "key_expiry", format_timestamp(datetime.now(timezone.utc) + timedelta(hours=1)))
        h["keyMaterial"]["nonce"] = body.get("nonce", km["nonce"])
        status = await post_to_us(CallbackKind.HI_REQUEST, data, hip=body["hip_id"], request_id=body.get("request_id"))
        return {"status": status, "transaction_id": data["transactionId"]}

    @app.post("/_control/profile")
    async def set_profile(body: dict):
        """Which TEST ABHA the next M1 login verifies (ABHANumber, preferredAbhaAddress, …)."""
        state.profile.update(body)
        return {"ok": True}

    @app.post("/_hiu/push")
    async def hiu_push(request: Request):
        """The fake HIU's dataPushUrl (tests and the live check)."""
        if state.hiu is None:
            return JSONResponse({"error": "no HIU"}, 404)
        return Response(status_code=state.hiu.receive(await request.json()))

    @app.post("/_control/discover")
    async def discover(body: dict):
        data = fixture("discover")
        data["transactionId"] = body.get("transaction_id") or str(uuid.uuid4())
        p = data["patient"]
        p.update(id=body.get("abha_address", "someone@sbx"), name=body.get("name", ""), gender=body.get("gender", ""),
                 yearOfBirth=body.get("year_of_birth"))
        ids = []
        if body.get("mobile"):
            ids.append({"type": "MOBILE", "value": body["mobile"]})
        if body.get("abha_number"):
            ids.append({"type": "ABHA_NUMBER", "value": body["abha_number"]})
        p["verifiedIdentifiers"] = ids
        status = await post_to_us(CallbackKind.DISCOVER, data, hip=body["hip_id"], request_id=body.get("request_id"))
        return {"status": status, "transaction_id": data["transactionId"]}

    @app.post("/_control/link-init")
    async def link_init(body: dict):
        data = fixture("link_init")
        data["transactionId"] = body["transaction_id"]
        data["abhaAddress"] = body.get("abha_address", "someone@sbx")
        data["patient"] = [{"referenceNumber": body["patient_reference"],
                            "careContexts": [{"referenceNumber": r} for r in body["care_contexts"]],
                            "hiType": "DiagnosticReport", "count": len(body["care_contexts"])}]
        status = await post_to_us(CallbackKind.LINK_INIT, data, hip=body["hip_id"], request_id=body.get("request_id"))
        return {"status": status}

    @app.post("/_control/link-confirm")
    async def link_confirm(body: dict):
        data = fixture("link_confirm")
        data["confirmation"] = {"linkRefNumber": body["link_ref"], "token": body["otp"]}
        status = await post_to_us(CallbackKind.LINK_CONFIRM, data, hip=body["hip_id"],
                                  request_id=body.get("request_id"))
        return {"status": status}

    @app.get("/_control/state")
    async def get_state():
        """For the live check: what the fake received (op names and decoded bodies — test data only)."""
        return {"requests": [{"op": r.op, "headers": {k: v for k, v in r.headers.items() if k != "Authorization"},
                              "body": r.body, "decrypted": r.decrypted} for r in state.requests],
                "callbacks": [{"path": p, "status": s} for p, _h, _b, s in state.callbacks_sent],
                "hiu": state.hiu.summary() if state.hiu is not None else None,
                "session_calls": state.session_calls}

    # ------------------------------------------------------------------------------------------------ the gateway
    @app.post(SPECS[Op.SESSION].path)
    async def session(request: Request):
        body = await request.json()
        _record(request, Op.SESSION.value, body)
        if body.get("grantType") != "client_credentials" or not body.get("clientSecret"):
            return JSONResponse(fixture("error") | {"error": {"code": "FAKE-401", "message": "bad client"}}, 401)
        state.session_calls += 1
        token = f"fake-token-{state.session_calls}-{uuid.uuid4().hex[:8]}"
        state.tokens_issued.append(token)
        return fixture("session") | {"accessToken": token, "expiresIn": state.expires_in,
                                     "refreshToken": f"fake-refresh-{state.session_calls}"}

    @app.api_route("/{path:path}", methods=["GET", "POST", "PATCH"])
    async def gateway(path: str, request: Request):
        op = _BY_ROUTE.get((request.method, "/" + path))
        if op is None:
            return JSONResponse({"error": {"code": "FAKE-404", "message": "no such path"}}, 404)
        raw = await request.body()
        body = json.loads(raw) if raw else None
        entry = _record(request, op.value, body)
        queued = state.error_next.get(op.value)
        if queued:
            status, code = queued.pop(0)
            return JSONResponse({"error": {"code": code, "message": "fake error"}} if code else {}, status)
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in state.tokens_issued:
            return JSONResponse({"error": {"code": "FAKE-401", "message": "no session"}}, 401)
        spec = SPECS[op]
        if spec.mode == "callback":
            name, kind = _ANSWERS[op]
            answers = state.answer_next.get(op.value)
            answer = answers.pop(0) if answers else "SUCCESS"
            if answer == "SUCCESS":
                data = fixture(name)
                if "abhaAddress" in data:
                    data["abhaAddress"] = (body or {}).get("abhaAddress", "")
                if op == Op.GENERATE_LINK_TOKEN:
                    data["linkToken"] = f"fake-link-token-{uuid.uuid4().hex[:12]}"
            else:
                data = fixture("error")
                data["error"] = {"code": answer, "message": "fake error answer"}
            data["response"] = {"requestId": entry.headers.get("REQUEST-ID", "")}
            await post_to_us(kind, data, hip=entry.headers.get("X-HIP-ID"))
            return Response(status_code=202)
        return await _sync_answer(op, entry, body)

    async def _sync_answer(op: Op, entry: FakeRequest, body: Any):
        if op == Op.BRIDGE_SERVICES:
            return fixture("bridge_services") | {"services": state.bridge_services}
        if op in (Op.ABHA_CERT, Op.PHR_CERT):
            return fixture("abha_cert") | {"publicKey": state.public_key_b64("abha" if op == Op.ABHA_CERT else "phr")}
        if op == Op.ABHA_LOGIN_OTP:
            entry.decrypted["loginId"] = _decrypt(state, body["loginId"])
            if state.known_numbers is not None and entry.decrypted["loginId"] not in state.known_numbers:
                return JSONResponse({"error": {"code": "FAKE-404", "message": "ABHA not found"}}, 400)
            return fixture("abha_login_otp") | {"txnId": state.next_id("txn")}
        if op == Op.PHR_SEARCH:
            if state.known_addresses is not None and body.get("abhaAddress") not in state.known_addresses:
                return JSONResponse({"error": {"code": "FAKE-404", "message": "ABHA address not found"}}, 404)
            return fixture("phr_search") | {"abhaAddress": body.get("abhaAddress", "")}
        if op == Op.PHR_LOGIN_OTP:
            entry.decrypted["loginId"] = _decrypt(state, body["loginId"], "phr")
            return fixture("phr_login_otp") | {"txnId": state.next_id("txn")}
        if op in (Op.ABHA_LOGIN_VERIFY, Op.PHR_LOGIN_VERIFY):
            otp = _decrypt(state, body["authData"]["otp"]["otpValue"], "abha" if op == Op.ABHA_LOGIN_VERIFY else "phr")
            entry.decrypted["otpValue"] = otp
            if otp != state.otp:
                return JSONResponse({"error": {"code": "FAKE-1001", "message": "OTP did not match"}}, 400)
            if op == Op.PHR_LOGIN_VERIFY:
                return fixture("phr_login_verify") | {"token": state.next_id("x-token"), "profile": state.profile}
            accounts = state.accounts if state.accounts is not None else [
                {"ABHANumber": state.profile["ABHANumber"], "preferredAbhaAddress": state.profile["preferredAbhaAddress"],
                 "name": "Meena Test"}]
            return fixture("abha_login_verify") | {"token": state.next_id("t-token"), "accounts": accounts}
        if op == Op.ABHA_VERIFY_USER:
            return fixture("abha_verify_user") | {"token": state.next_id("x-token")}
        if op == Op.ABHA_PROFILE:
            if "X-token" not in entry.headers:
                return JSONResponse({"error": {"code": "FAKE-401", "message": "no user token"}}, 401)
            return fixture("abha_profile") | state.profile
        return JSONResponse({}, 202)   # replies (on-discover, on-init, on-confirm, on-notify, on-request) and notify

    app.state.fake = state
    app.state.post_to_us = post_to_us
    return app


def fixture_copy(name: str) -> dict:
    return copy.deepcopy(fixture(name))
