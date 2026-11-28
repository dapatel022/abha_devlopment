"""THE one table of ABDM operations: every path we call and every callback path ABDM calls on us (P6-1 "never guess").

SOURCE: the research note docs/research/06-abdm-hiecm-v3.md §2.2–2.4, which read each endpoint's page on
docs.abdm.gov.in (2026-11-28) — NOT re-read here (no network access to abdm.gov.in in Part A; ledger Ruling G0-1).
ABDM's own portal warns that its shapes are unconfirmed against the sandbox; Part B corrects them HERE (and in the fake
gateway's fixtures) in one place. Until then: "works against our fake gateway; NOT tested on the sandbox".
"""

from __future__ import annotations

import enum


class Op(enum.StrEnum):
    """Every outgoing call (the ``abdm_op`` database enum is built from this)."""
    SESSION = "SESSION"
    BRIDGE_SERVICES = "BRIDGE_SERVICES"
    BRIDGE_URL = "BRIDGE_URL"
    GENERATE_LINK_TOKEN = "GENERATE_LINK_TOKEN"
    LINK_CARE_CONTEXT = "LINK_CARE_CONTEXT"
    CONTEXT_NOTIFY = "CONTEXT_NOTIFY"
    SMS_NOTIFY = "SMS_NOTIFY"
    ON_DISCOVER = "ON_DISCOVER"
    ON_LINK_INIT = "ON_LINK_INIT"
    ON_LINK_CONFIRM = "ON_LINK_CONFIRM"
    CONSENT_ON_NOTIFY = "CONSENT_ON_NOTIFY"
    HI_ON_REQUEST = "HI_ON_REQUEST"
    HI_NOTIFY = "HI_NOTIFY"
    ABHA_CERT = "ABHA_CERT"
    ABHA_LOGIN_OTP = "ABHA_LOGIN_OTP"
    ABHA_LOGIN_VERIFY = "ABHA_LOGIN_VERIFY"
    ABHA_VERIFY_USER = "ABHA_VERIFY_USER"
    ABHA_PROFILE = "ABHA_PROFILE"
    PHR_CERT = "PHR_CERT"
    PHR_SEARCH = "PHR_SEARCH"
    PHR_LOGIN_OTP = "PHR_LOGIN_OTP"
    PHR_LOGIN_VERIFY = "PHR_LOGIN_VERIFY"


class CallbackKind(enum.StrEnum):
    """Every callback ABDM posts to us (the ``abdm_callback_kind`` database enum is built from this)."""
    ON_GENERATE_TOKEN = "ON_GENERATE_TOKEN"
    ON_CARECONTEXT = "ON_CARECONTEXT"
    CONTEXT_ON_NOTIFY = "CONTEXT_ON_NOTIFY"
    SMS_ON_NOTIFY = "SMS_ON_NOTIFY"
    DISCOVER = "DISCOVER"
    LINK_INIT = "LINK_INIT"
    LINK_CONFIRM = "LINK_CONFIRM"
    CONSENT_HIP_NOTIFY = "CONSENT_HIP_NOTIFY"
    HI_REQUEST = "HI_REQUEST"


from dataclasses import dataclass  # noqa: E402
from typing import Literal  # noqa: E402


@dataclass(frozen=True)
class OpSpec:
    method: str
    path: str
    host: Literal["gateway", "abha"]
    #: "callback": ABDM answers 202 and later posts ``answer_kind`` to us; "sync": the HTTP answer is the answer.
    mode: Literal["callback", "sync"]
    #: NEVER: single-use values (OTPs) — sent once, inline, never queued, never retried, never stored (P6-7).
    retry: Literal["SAFE", "NEVER"]
    facility_header: Literal["hip", "hiu"] | None
    answer_kind: CallbackKind | None


def _g(method, path, mode="sync", facility=None, answer=None):
    return OpSpec(method, path, "gateway", mode, "SAFE", facility, answer)


def _a(method, path, retry="SAFE"):
    return OpSpec(method, path, "abha", "sync", retry, None, None)


#: Research §2.2 (gateway, bridge), §2.3 (M1), §2.4 (M2: linking, discovery, consent, data flow). Replies to ABDM's own
#: callbacks (on-discover, on-init, on-confirm, consent on-notify, on-request) and the transfer notify are "sync": ABDM
#: answers them 202 and sends nothing further.
SPECS: dict[Op, OpSpec] = {
    Op.SESSION: _g("POST", "/api/hiecm/gateway/v3/sessions"),
    Op.BRIDGE_SERVICES: _g("GET", "/api/hiecm/gateway/v3/bridge-services"),
    Op.BRIDGE_URL: _g("PATCH", "/api/hiecm/gateway/v3/bridge/url"),
    Op.GENERATE_LINK_TOKEN: _g("POST", "/api/hiecm/v3/token/generate-token", "callback", "hip",
                               CallbackKind.ON_GENERATE_TOKEN),
    Op.LINK_CARE_CONTEXT: _g("POST", "/api/hiecm/hip/v3/link/carecontext", "callback", "hip", CallbackKind.ON_CARECONTEXT),
    Op.CONTEXT_NOTIFY: _g("POST", "/api/hiecm/hip/v3/link/context/notify", "callback", "hip",
                          CallbackKind.CONTEXT_ON_NOTIFY),
    Op.SMS_NOTIFY: _g("POST", "/api/hiecm/hip/v3/link/patient/links/sms/notify2", "callback", "hip",
                      CallbackKind.SMS_ON_NOTIFY),
    Op.ON_DISCOVER: _g("POST", "/api/hiecm/user-initiated-linking/v3/patient/care-context/on-discover", "sync", "hip"),
    Op.ON_LINK_INIT: _g("POST", "/api/hiecm/user-initiated-linking/v3/link/care-context/on-init", "sync", "hip"),
    Op.ON_LINK_CONFIRM: _g("POST", "/api/hiecm/user-initiated-linking/v3/link/care-context/on-confirm", "sync", "hip"),
    Op.CONSENT_ON_NOTIFY: _g("POST", "/api/hiecm/consent/v3/request/hip/on-notify", "sync", "hip"),
    Op.HI_ON_REQUEST: _g("POST", "/api/hiecm/data-flow/v3/health-information/hip/on-request", "sync", "hip"),
    Op.HI_NOTIFY: _g("POST", "/api/hiecm/data-flow/v3/health-information/notify", "sync", "hip"),
    Op.ABHA_CERT: _a("GET", "/abha/api/v3/profile/public/certificate"),
    Op.ABHA_LOGIN_OTP: _a("POST", "/abha/api/v3/profile/login/request/otp", "NEVER"),
    Op.ABHA_LOGIN_VERIFY: _a("POST", "/abha/api/v3/profile/login/verify", "NEVER"),
    Op.ABHA_VERIFY_USER: _a("POST", "/abha/api/v3/profile/login/verify/user", "NEVER"),
    Op.ABHA_PROFILE: _a("GET", "/abha/api/v3/profile/account"),
    Op.PHR_CERT: _a("GET", "/abha/api/v3/phr/app/login/public/certificate"),
    Op.PHR_SEARCH: _a("POST", "/abha/api/v3/phr/web/login/abha/search"),
    Op.PHR_LOGIN_OTP: _a("POST", "/abha/api/v3/phr/web/login/abha/request/otp", "NEVER"),
    Op.PHR_LOGIN_VERIFY: _a("POST", "/abha/api/v3/phr/web/login/abha/verify", "NEVER"),
}

NO_RETRY: frozenset[Op] = frozenset(op for op, spec in SPECS.items() if spec.retry == "NEVER")

#: Where ABDM posts each callback, under our ``ABDM_CALLBACK_PUBLIC_BASE_URL`` (research §2.4).
CALLBACK_PATHS: dict[CallbackKind, str] = {
    CallbackKind.ON_GENERATE_TOKEN: "/api/v3/hip/token/on-generate-token",
    CallbackKind.ON_CARECONTEXT: "/api/v3/link/on_carecontext",
    CallbackKind.CONTEXT_ON_NOTIFY: "/api/v3/links/context/on-notify",
    CallbackKind.SMS_ON_NOTIFY: "/api/v3/patients/sms/on-notify",
    CallbackKind.DISCOVER: "/api/v3/hip/patient/care-context/discover",
    CallbackKind.LINK_INIT: "/api/v3/hip/link/care-context/init",
    CallbackKind.LINK_CONFIRM: "/api/v3/hip/link/care-context/confirm",
    CallbackKind.CONSENT_HIP_NOTIFY: "/api/v3/consent/request/hip/notify",
    CallbackKind.HI_REQUEST: "/api/v3/hip/health-information/request",
}

#: The kinds that answer one of OUR requests (they carry ``response.requestId``).
RESPONSE_KINDS: frozenset[CallbackKind] = frozenset(spec.answer_kind for spec in SPECS.values() if spec.answer_kind)
