"""Plan WEB task B10 (web review round 1, SEC-2): invite and key-claim tokens can travel in a POST BODY —
``POST /api/v1/public/invites/peek|complete`` and ``POST /api/v1/public/api-key-claims/peek|collect`` — so no proxy log
or browser history keeps them. The GET/POST-by-path routes keep working until the web app has moved (ledger B10). Each
test names the mutation it kills."""

from __future__ import annotations

import re

from tests.test_joining import LAB_JOIN, LAB_PHONE, OP, invite_lab, latest_token
from tests.test_people import latest_message_body
from tests.test_verification_eligibility import CE_EVIDENCE, decide


async def test_invite_peek_and_complete_with_the_token_in_the_body(client, operator_key, owner_conn):
    """The body routes answer exactly what the path routes answer; the invite is used once whichever door used it.
    *Kills:* a body route that does not consume the invite (a second use)."""
    invited = await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    by_body = await client.post("/api/v1/public/invites/peek", json={"token": token})
    by_path = await client.get(f"/api/v1/public/invites/{token}")
    assert by_body.status_code == by_path.status_code == 200 and by_body.json() == by_path.json()
    done = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN})
    assert done.status_code == 200, done.text
    assert done.json()["member_id"] == invited["member_id"] and done.json()["channel_confirmed"] is True
    for again in (await client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN}),
                  await client.post(f"/api/v1/public/invites/{token}", json=LAB_JOIN),
                  await client.post("/api/v1/public/invites/peek", json={"token": token})):
        assert again.status_code == 404 and again.json()["detail"]["code"] == "INVITE_NOT_FOUND"


async def test_unknown_or_malformed_tokens_answer_like_the_path_routes(client):
    for token in ("oni_" + "x" * 43, "nonsense", ""):
        body = await client.post("/api/v1/public/invites/peek", json={"token": token})
        assert body.status_code == 404 and body.json()["detail"]["code"] == "INVITE_NOT_FOUND", token
        claim = await client.post("/api/v1/public/api-key-claims/peek", json={"token": token})
        assert claim.status_code == 404, token
    assert (await client.post("/api/v1/public/invites/peek", json={"token": "x" * 201})).status_code == 422
    assert (await client.post("/api/v1/public/invites/peek", json={"token": "oni_x", "extra": 1})).status_code == 422


async def test_the_body_routes_are_not_captured_by_the_token_routes(client, operator_key):
    """Literal routes before ``/{token}`` (rule 11): "peek" and "complete" are never read as a token."""
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    r = await client.post("/api/v1/public/invites/peek", json={"token": token})
    assert r.status_code == 200 and r.json()["purpose"] == "MEMBER_JOIN"


async def test_key_claim_peek_and_collect_with_the_token_in_the_body(client, operator_key, owner_conn):
    """The key is shown once, through the body door; the path door then refuses the used claim. *Kills:* a collect
    route that issues a second key for the same claim."""
    await invite_lab(client, operator_key, phone="9000008451", kind="APP", name="Body Claim EHR")
    token = await latest_token("+919000008451")
    join = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {
        "kind": "APP", "legal_name": "Body Claim EHR – TEST ONLY", "app_kind": "EHR",
        "webhook_url": "https://ehr.test/h"}})
    assert join.status_code == 200, join.text
    member_id = join.json()["member_id"]
    evidence = (await client.post(f"/api/v1/admin/members/{member_id}/evidence", json={
        **CE_EVIDENCE, "kind": "COMPANY_REGISTRATION"}, headers=OP(operator_key))).json()
    assert (await decide(client, operator_key, member_id, evidence_ids=[evidence["id"]])).status_code == 200
    r = await client.post(f"/api/v1/admin/members/{member_id}/api-key-claims", json={"name": "ehr production"},
                          headers=OP(operator_key))
    assert r.status_code == 201, r.text
    claim = re.search(r"/claim-key/(oni_[A-Za-z0-9_-]+)", await latest_message_body("+919000008451")).group(1)
    peek = await client.post("/api/v1/public/api-key-claims/peek", json={"token": claim})
    assert peek.status_code == 200 and peek.json() == (await client.get(f"/api/v1/public/api-key-claims/{claim}")
                                                       ).json()
    assert (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": False})
            ).status_code == 422
    got = await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})
    assert got.status_code == 201 and got.json()["key"].startswith("onk_")
    me = await client.get("/api/v1/members/me", headers={"X-API-Key": got.json()["key"]})
    assert me.json()["id"] == member_id
    for again in (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True}),
                  await client.post(f"/api/v1/public/api-key-claims/{claim}", json={"claim": True})):
        assert again.status_code == 404
    # an invite token is not a claim token (and vice versa), through the body doors too
    assert (await client.post("/api/v1/public/invites/peek", json={"token": claim})).status_code == 404


async def test_the_path_routes_still_work(client, operator_key):
    """KEEP the GET/POST-by-path routes until the web moves (ledger B10). *Kills:* removing them now."""
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    assert (await client.get(f"/api/v1/public/invites/{token}")).status_code == 200
    assert (await client.post(f"/api/v1/public/invites/{token}", json=LAB_JOIN)).status_code == 200
