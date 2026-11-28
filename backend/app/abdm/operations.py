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
