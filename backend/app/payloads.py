"""Typed audit-detail and outbox-payload schemas: THE ALLOW-LIST.

★ WHY. Plan 01 guarded these payloads with a deny-list (key names and value shapes). A deny-list
  misses what it never imagined — a person's name under an innocent key (NB-002) — and refuses
  ordinary fields that merely sound risky (``phone_verified``, ``otp_expires_at``: NB-001). Now
  every audit action and every outbox event type has ONE declared schema here; anything not
  declared is refused. The regex guard still runs on the values as a backstop.

★ RULES FOR ADDING A SCHEMA.
  - ids (UUID), enums/Literals, booleans, bounded counts, timestamps. Nothing else.
  - NO free text, ever: notes and reasons are stored on their own rows, the audit row points at
    them by id. No names, phone numbers, addresses, registration numbers, HPR/HFR/NABL ids.
  - Every production schema is in this file, so a reviewer reads one file to know everything
    the append-only audit trail and the outbox can hold.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.security.identifiers import AuditPolicyError, assert_clean_payload, assert_no_identifier

Count = Annotated[int, Field(ge=0, le=1_000_000)]
KeyPrefix = Annotated[str, Field(pattern=r"^onk_[A-Za-z0-9_-]{8}$")]
Kind = Literal["CLINIC", "LAB", "APP"]
Channel = Literal["SMS", "WHATSAPP", "EMAIL"]
Decision = Literal["APPROVE", "REJECT"]
UserRole = Literal["DOCTOR", "CLINIC_STAFF", "CLINIC_ADMIN", "LAB_STAFF", "LAB_ADMIN", "OPERATOR"]
SuspensionReason = Literal["REGISTRATION_LAPSED", "COMPLAINT", "NON_PAYMENT", "OPERATOR_REVIEW", "OTHER"]
EvidenceKind = Literal["CE_REGISTRATION", "NABL_CERTIFICATE", "MEDICAL_COUNCIL_REGISTRATION", "HFR_LOOKUP",
                       "HPR_LOOKUP", "COMPANY_REGISTRATION", "OTHER"]
#: Names of profile fields — the field NAMES only, never their values.
FieldCode = Literal["legal_name", "address_line1", "address_line2", "city", "district", "state", "pincode",
                    "hfr_id", "ce_registration_number", "ce_registration_state", "location", "opening_hours",
                    "nabl_number", "app_kind", "webhook_url", "abdm_client_id", "doctors", "contact"]


class Payload(BaseModel):
    """Base for every production schema: unknown fields are refused."""
    model_config = ConfigDict(extra="forbid", frozen=True)


class OpenTestPayload(BaseModel):
    """TEST-ONLY: accepts any fields; the extras go through the full deny-list guard."""
    model_config = ConfigDict(extra="allow", frozen=True)


_AUDIT: dict[str, type[BaseModel]] = {}
_EVENTS: dict[str, type[BaseModel]] = {}


def _register(registry: dict[str, type[BaseModel]], name: str, schema: type[BaseModel]) -> None:
    existing = registry.get(name)
    if existing is not None and existing is not schema:
        raise ValueError(f"{name} already has a schema")
    registry[name] = schema


def register_audit(action: str, schema: type[BaseModel]) -> None:
    _register(_AUDIT, action, schema)


def register_event(event_type: str, schema: type[BaseModel]) -> None:
    _register(_EVENTS, event_type, schema)


def assert_clean_values(value: Any, path: str = "payload") -> None:
    """Backstop on VALUES only (key names are fixed by the schema, so they are not re-checked:
    that is what refused ``phone_verified``)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).endswith("_paise") and isinstance(item, int) and not isinstance(item, bool):
                continue    # plan 07 round 3 (security M-2): an amount of money is never an identifier
            assert_clean_values(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            assert_clean_values(item, f"{path}[{index}]")
    else:
        assert_no_identifier(value, path)


def _validate(registry: dict[str, type[BaseModel]], label: str, name: str, data: Any) -> dict:
    schema = registry.get(name)
    if schema is None:
        raise AuditPolicyError(f"no {label} schema is registered for '{name}'")
    if isinstance(data, BaseModel):
        if not isinstance(data, schema):
            raise AuditPolicyError(f"'{name}' needs a {schema.__name__}")
        model = data
    else:
        try:
            model = schema.model_validate(data or {})
        except ValidationError:
            # Never echo the error: it carries the offending value.
            raise AuditPolicyError(f"the {label} for '{name}' does not match its schema") from None
    dumped = model.model_dump(mode="json", exclude_none=True)
    if schema.model_config.get("extra") == "allow":
        assert_clean_payload(dumped, label)
    else:
        assert_clean_values(dumped, label)
    return dumped


def validate_audit_detail(action: str, detail: dict | BaseModel | None) -> dict:
    return _validate(_AUDIT, "detail", action, detail)


def validate_event_payload(event_type: str, payload: dict | BaseModel | None) -> dict:
    return _validate(_EVENTS, "payload", event_type, payload)


# =========================================================================== audit actions


class MemberCreatedDetail(Payload):
    kind: Kind


class ApiKeyCreatedDetail(Payload):
    key_id: uuid.UUID
    key_prefix: KeyPrefix
    role: Literal["MEMBER", "OPERATOR"]


class ApiKeyRevokedDetail(Payload):
    key_id: uuid.UUID
    key_prefix: KeyPrefix


class OutboxRequeuedDetail(Payload):
    count: Count


class UnreadableHoldsClearedDetail(Payload):
    """Review round 3 (J-8): the owner cleared unreadable stamps from held-text rows (later sweeps try them again)."""
    count: Count
    selected_by: Literal["ids", "key_fingerprint"]


class ChangedFieldsDetail(Payload):
    changed_fields: list[FieldCode] = Field(max_length=20)


class DoctorDetail(Payload):
    doctor_id: uuid.UUID


class EvidenceAddedDetail(Payload):
    evidence_id: uuid.UUID
    kind: EvidenceKind
    source: Literal["MEMBER", "OPERATOR"]
    doctor_id: uuid.UUID | None = None


class UserCreatedDetail(Payload):
    user_id: uuid.UUID


class MembershipCreatedDetail(Payload):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    role: UserRole


class MembershipRevokedDetail(Payload):
    membership_id: uuid.UUID
    role: UserRole


class SignedInDetail(Payload):
    session_id: uuid.UUID
    channel: Literal["SMS", "EMAIL"]


class SignedOutDetail(Payload):
    session_id: uuid.UUID


class MemberInvitedDetail(Payload):
    kind: Kind
    channel: Channel
    invite_id: uuid.UUID
    nominated: bool


class SignedUpDetail(Payload):
    kind: Kind
    channel: Channel
    invite_id: uuid.UUID


class InviteChannelDetail(Payload):
    invite_id: uuid.UUID
    channel: Channel


class StaffInvitedDetail(Payload):
    invite_id: uuid.UUID
    role: UserRole


class InviteAcceptedDetail(Payload):
    invite_id: uuid.UUID


class AuthorisationGrantedDetail(Payload):
    authorisation_id: uuid.UUID
    clinic_member_id: uuid.UUID
    app_member_id: uuid.UUID


class AuthorisationRevokedDetail(Payload):
    authorisation_id: uuid.UUID


class EmptyDetail(Payload):
    pass


class VerificationDecidedDetail(Payload):
    decision: Decision
    evidence_count: Count


class DoctorVerificationDecidedDetail(VerificationDecidedDetail):
    doctor_id: uuid.UUID


class SuspendedDetail(Payload):
    reason: SuspensionReason
    #: Plan 07 review round 1 (security M-6, owner Q-3): a LAB's billing stage when it was suspended — so a
    #: money-motivated suspension under another reason can be spotted. Codes only.
    billing_stage: Literal["CLEAR", "DUE", "OVERDUE", "PAST_GRACE"] | None = None


class SuspensionReasonChangedDetail(Payload):
    """Plan 07 review round 2 (L-1): a safety reason replaced a NON_PAYMENT suspension. Codes only."""
    from_reason: SuspensionReason
    reason: SuspensionReason
    billing_stage: Literal["CLEAR", "DUE", "OVERDUE", "PAST_GRACE"] | None = None


class AcceptingOrdersDetail(Payload):
    accepting: bool


class EvidenceCountDetail(Payload):
    evidence_count: Count


register_audit("member.reverification_required", ChangedFieldsDetail)
register_audit("member.nabl_verified", EvidenceCountDetail)
register_audit("doctor.deactivated", DoctorDetail)
register_audit("doctor.reactivated", DoctorDetail)
class DoctorLinkDetail(Payload):
    doctor_id: uuid.UUID
    via: Literal["JOIN", "ACCEPT", "STAFF_INVITE", "SELF", "ADMIN", "OPERATOR", "MEMBERSHIP_REVOKED"]


class DoctorLinkSkippedDetail(Payload):
    doctor_id: uuid.UUID
    reason: Literal["ALREADY_LINKED", "DOCTOR_HAS_LOGIN", "DOCTOR_INACTIVE", "DOCTOR_PREVIOUSLY_LINKED"]


class DoctorRelinkedDetail(Payload):
    doctor_id: uuid.UUID
    via: Literal["STAFF_INVITE", "OPERATOR"]
    same_person: bool


register_audit("doctor.login_linked", DoctorLinkDetail)
register_audit("doctor.login_relinked", DoctorRelinkedDetail)
register_audit("doctor.login_link_skipped", DoctorLinkSkippedDetail)
register_audit("member.verification_decided", VerificationDecidedDetail)
register_audit("doctor.verification_decided", DoctorVerificationDecidedDetail)
register_audit("member.suspended", SuspendedDetail)
register_audit("member.suspension_reason_changed", SuspensionReasonChangedDetail)
class UnsuspendedDetail(Payload):
    """Plan 07 review round 3 (spec M-4): the reason lifted and, for a LAB, its billing stage and the money it owed at
    that moment — so the operator sees an owing lab become active. Codes and paise only."""
    lifted_reason: SuspensionReason | None = None
    billing_stage: Literal["CLEAR", "DUE", "OVERDUE", "PAST_GRACE"] | None = None
    unpaid_paise: Annotated[int, Field(ge=0, le=10**13)] | None = None


register_audit("member.unsuspended", UnsuspendedDetail)
register_audit("member.channel_revoked", EmptyDetail)
register_audit("member.accepting_orders_changed", AcceptingOrdersDetail)
register_audit("app_authorisation.granted", AuthorisationGrantedDetail)
register_audit("app_authorisation.revoked", AuthorisationRevokedDetail)
class ContactChangeRequestedDetail(InviteChannelDetail):
    old_contact_notified: bool


register_audit("api_key_claim.issued", InviteChannelDetail)
register_audit("member.contact_change_requested", ContactChangeRequestedDetail)
register_audit("doctor.login_unlinked", DoctorLinkDetail)
register_audit("member.contact_changed", InviteChannelDetail)
register_audit("member.invited", MemberInvitedDetail)
register_audit("member.signed_up", SignedUpDetail)
register_audit("invite.reissued", InviteChannelDetail)
register_audit("member.joined", InviteChannelDetail)
register_audit("staff.invited", StaffInvitedDetail)
register_audit("invite.accepted", InviteAcceptedDetail)
register_audit("staff_invite.revoked", InviteAcceptedDetail)
class MembershipActivatedDetail(Payload):
    membership_id: uuid.UUID


register_audit("membership.accepted", MembershipActivatedDetail)
register_audit("membership.declined", MembershipActivatedDetail)
register_audit("user.email_confirmed", UserCreatedDetail)
register_audit("user.created", UserCreatedDetail)
register_audit("membership.created", MembershipCreatedDetail)
register_audit("membership.revoked", MembershipRevokedDetail)
register_audit("user.signed_in", SignedInDetail)
register_audit("user.signed_out", SignedOutDetail)
register_audit("member.created", MemberCreatedDetail)
register_audit("member.profile_updated", ChangedFieldsDetail)
register_audit("member.verification_reset", ChangedFieldsDetail)
register_audit("doctor.added", DoctorDetail)
register_audit("evidence.added", EvidenceAddedDetail)
register_audit("api_key.created", ApiKeyCreatedDetail)
register_audit("api_key.revoked", ApiKeyRevokedDetail)
register_audit("outbox.requeued", OutboxRequeuedDetail)
register_audit("held_texts.unreadable_cleared", UnreadableHoldsClearedDetail)


# =========================================================================== outbox events


class MemberCreatedEvent(Payload):
    member_id: uuid.UUID
    kind: Kind


class MessageRequestedEvent(Payload):
    message_id: uuid.UUID


register_event("member.created", MemberCreatedEvent)
class OtpRequestedEvent(Payload):
    challenge_id: uuid.UUID


register_event("message.requested", MessageRequestedEvent)
register_event("otp.requested", OtpRequestedEvent)


# =========================================================================== plan 03: catalogue, prices, shortlist


class SeedLoadedDetail(Payload):
    created: Count
    updated: Count
    unchanged: Count
    seed_version: Count


class CatalogueTestAddedDetail(Payload):
    test_id: uuid.UUID
    is_panel: bool


class CatalogueTestDetail(Payload):
    test_id: uuid.UUID


register_audit("catalogue.seed_loaded", SeedLoadedDetail)
register_audit("catalogue.test_added", CatalogueTestAddedDetail)
register_audit("catalogue.test_retired", CatalogueTestDetail)


class LabTestsUpdatedDetail(Payload):
    """Counts only: the offer rows hold the prices; the trail records that the lab changed them."""
    created: Count
    updated: Count
    withdrawn: Count
    reinstated: Count


register_audit("lab_tests.updated", LabTestsUpdatedDetail)


class PincodesLoadedDetail(Payload):
    created: Count
    updated: Count
    unchanged: Count
    reinstated: Count = 0
    withdrawn: Count = 0


register_audit("pincodes.loaded", PincodesLoadedDetail)


class ShortlistAddedDetail(Payload):
    entry_id: uuid.UUID
    doctor_id: uuid.UUID
    lab_member_id: uuid.UUID


class ShortlistRemovedDetail(Payload):
    entry_id: uuid.UUID
    doctor_id: uuid.UUID


register_audit("shortlist.added", ShortlistAddedDetail)
register_audit("shortlist.removed", ShortlistRemovedDetail)


# =========================================================================== plan 04A: orders


from app.orders.states import ChoiceMode as _ChoiceMode  # noqa: E402
from app.orders.states import Door as _Door  # noqa: E402
from app.orders.states import Urgency as _Urgency  # noqa: E402


class OrderCreatedDetail(Payload):
    """Plan 05: the Literals are DERIVED from their enums (DONT-DO #56); ``family`` — placed by a family app. The
    family facts themselves (account, relationship, consent) never enter an audit row."""
    order_id: uuid.UUID
    choice_mode: Literal[tuple(m.value for m in _ChoiceMode)]  # type: ignore[valid-type]
    test_count: Count
    urgency: Literal[tuple(u.value for u in _Urgency)]  # type: ignore[valid-type]
    door: Literal[tuple(d.value for d in _Door)]  # type: ignore[valid-type]
    family: bool = False


class OrderRefDetail(Payload):
    order_id: uuid.UUID


register_audit("order.created", OrderCreatedDetail)
register_audit("order.viewed", OrderRefDetail)


class OrdersListedDetail(Payload):
    """Round 1: a list shows patients' names, so it is a read too — the ids on the page (at most 100) and how many."""
    order_ids: list[uuid.UUID] = Field(max_length=100)
    count: Count


register_audit("orders.listed", OrdersListedDetail)
register_audit("order.link_resent", OrderRefDetail)  # round 2: the clinic sent the patient a new link


class SelfLinkDetail(Payload):
    """Plan WEB task B1a (O-5, W-3): the PATIENT asked for a new link on the web page and one was texted to the order's
    own phone. Ids and codes only: never the phone, the reference typed or the token."""
    order_id: uuid.UUID
    purpose: Literal["CHOICE", "RESULT"]
    via: Literal["RENEW", "FIND"]
    #: Web review round 2 (Z-13 (c)): the order's sender and clinic — whose budget the link used (ids only).
    sender_member_id: uuid.UUID
    clinic_member_id: uuid.UUID | None
    #: Web review round 3 (AA-8, SEC3-4): the order's lab when the patient asked (ids only; none before a lab).
    lab_member_id: uuid.UUID | None = None


register_audit("order.link_self_requested", SelfLinkDetail)
register_audit("order.support_viewed", OrderRefDetail)  # plan WEB B6: the operator's support view (ids only)


class TextStatusViewedDetail(Payload):
    """Plan WEB B6: the operator read a text-status list — which one, how many rows (and the window). Counts only."""
    view: Literal["PHONE_STATUS", "CANCELLED_ORDERS"]
    rows: Count
    days: Annotated[int, Field(ge=1, le=90)] | None = None


register_audit("texts.status_viewed", TextStatusViewedDetail)


class OperatorUserDeactivatedDetail(Payload):
    """Plan WEB B6 (CLI ``deactivate-operator-user``): an operator person ended."""
    user_id: uuid.UUID
    memberships_revoked: Count
    sessions_ended: Count
    deactivated: bool


register_audit("operator_user.deactivated", OperatorUserDeactivatedDetail)


class OrderVisibilityDetail(Payload):
    """Round 2 (ruling R2-6): the clinic switched "doctors see all the clinic's orders" on or off."""
    doctors_see_all_clinic_orders: bool


register_audit("member.order_visibility_changed", OrderVisibilityDetail)


class LabUnavailableEvent(Payload):
    member_id: uuid.UUID


register_event("lab.unavailable", LabUnavailableEvent)


# =========================================================================== plan 04A: webhooks (what LEAVES the network)

# Round 3 (data C-1): DERIVED from the one source of each list — a hand-written copy missed CLOSED_NOT_PERFORMED and
# every EHR-connected order failed to close (500). tests/test_plan04b_round3.py enumerates every value.
from app.orders.states import EventReason as _EventReason  # noqa: E402
from app.orders.states import OrderStatus as _OrderStatus  # noqa: E402

OrderStatusCode = Literal[tuple(s.value for s in _OrderStatus)]  # type: ignore[valid-type]
OrderReasonCode = Literal[tuple(r.value for r in _EventReason)]  # type: ignore[valid-type]


class WebhookOrderEvent(Payload):
    """The body of every order webhook: ids, statuses, reason codes, times. Receivers fetch details with their key."""
    id: uuid.UUID
    type: Literal["order.status_changed", "order.reminder_sent", "order.not_accepted_alert", "order.code_issued",
                  "order.stall_alert", "order.report_added", "order.report_corrected", "order.critical_result",
                  "order.critical_acknowledged", "order.critical_escalated", "order.recollection_requested",
                  "order.test_not_performed", "order.critical_unreached", "order.report_withdrawn",
                  "order.test_not_performed_cleared", "order.sample_recollected", "order.reminder_held",
                  "order.text_suppressed"]
    order_kind: Literal["LAB"]
    order_id: uuid.UUID
    seq: Count
    status: OrderStatusCode
    previous_status: OrderStatusCode | None = None
    reason: OrderReasonCode | None = None
    lab_id: uuid.UUID | None = None
    clinic_id: uuid.UUID | None = None
    doctor_id: uuid.UUID | None = None
    #: Only WHETHER structured clinical details (fasting, pregnancy, LMP) exist — never their values (round 1, O-14).
    clinical_details_present: bool
    occurred_at: datetime
    # ---- plan 04B (ruling R4B-14): which report, its version and flags — never a value, unit, test name or name.
    report_id: uuid.UUID | None = None
    report_version: Count | None = None
    #: After this report every test on the order is reported.
    report_final: bool | None = None
    report_critical: bool | None = None
    corrects_report_id: uuid.UUID | None = None
    tests_reported: Count | None = None
    tests_total: Count | None = None


register_event("webhook.order", WebhookOrderEvent)


# =========================================================================== plan 04B: results

class ReportFileUploadedDetail(Payload):
    order_id: uuid.UUID
    file_id: uuid.UUID
    size_bytes: Annotated[int, Field(ge=1, le=100 * 1024 * 1024)]


class ReportAddedDetail(Payload):
    order_id: uuid.UUID
    report_id: uuid.UUID
    version: Count
    kind: Literal["ORIGINAL", "CORRECTION"]
    critical: bool
    completes_order: bool
    test_count: Count
    value_count: Count


class ReportLinkDetail(Payload):
    order_id: uuid.UUID
    report_id: uuid.UUID
    link_id: uuid.UUID


from app.results.models import OPERATOR_CONTACT_REASONS as _OPERATOR_REASONS  # noqa: E402


class CriticalAcknowledgedDetail(Payload):
    order_id: uuid.UUID
    alert_count: Count
    #: Plan 05: DERIVED from the enum (DONT-DO #56) — LAB and APP_USER join for orders with no doctor; OPERATOR (review
    #: round 1, G-6).
    role: Literal[tuple(r.value for r in _AcknowledgedRole)]  # type: ignore[valid-type]
    #: Review round 1 (G-6): the operator's reason code (OPERATOR only). Round 2 (H-9): DERIVED from the one list
    #: (DONT-DO #56) — what the operator can truthfully record.
    reason: Literal[_OPERATOR_REASONS] | None = None  # type: ignore[valid-type]


class CriticalSeenInAppDetail(Payload):
    """Review round 1 (G-6): the family app's acknowledgement — recorded, closes nothing. Round 2 (security M-4): every
    person's acknowledgement is audited; ``first_seen`` — this one stamped the alert (later ones only audited)."""
    order_id: uuid.UUID
    alert_count: Count
    first_seen: bool | None = None


from app.results.models import AcknowledgedRole as _AcknowledgedRole  # noqa: E402
from app.results.models import AgreementChannel as _AgreementChannel  # noqa: E402


class AbhaAgreementDetail(Payload):
    order_id: uuid.UUID
    decision: Literal["AGREED", "DECLINED"]
    #: Plan 05: which door the answer came through (DERIVED from the enum, DONT-DO #56).
    channel: Literal[tuple(c.value for c in _AgreementChannel)] | None = None  # type: ignore[valid-type]
    #: Plan 06 review round 2 (Q-1): which question the answer was to (``results.abha.QUESTIONS``).
    question_version: Literal["ABHA_Q1", "ABDM_PHR_LINK_1", "FAMILY_APP_UNSPECIFIED",  # round 3 (spec M-1)
                              "FAMILY_APP_ABHA_Q1"] | None = None


class AbhaSenderStatementDetail(Payload):
    """Plan 06 review round 2 (Q-1): a clinic (or its EHR) sent "agree" with its M1 verification — its STATEMENT only,
    never the patient's agreement: the order, the answer, the verification (an id)."""
    order_id: uuid.UUID
    agree: bool
    abha_verification_id: uuid.UUID
    counts_as_agreement: Literal[False] = False


register_audit("report_file.uploaded", ReportFileUploadedDetail)
register_audit("report.added", ReportAddedDetail)
register_audit("order.results_viewed", OrderRefDetail)
register_audit("order.results_reviewed", OrderRefDetail)   # round 3 (ruling E-7)


class ReportRefDetail(Payload):
    """Final check (NEW-C): a lab read its own report by id (ruling F-4) — which order, which report."""
    order_id: uuid.UUID
    report_id: uuid.UUID


register_audit("report.viewed", ReportRefDetail)
register_audit("report.download_link_issued", ReportLinkDetail)
register_audit("report.downloaded", ReportLinkDetail)
register_audit("critical.acknowledged", CriticalAcknowledgedDetail)
register_audit("critical.seen_in_app", CriticalSeenInAppDetail)
register_audit("abha.agreement_recorded", AbhaAgreementDetail)
register_audit("abha.sender_statement_recorded", AbhaSenderStatementDetail)


class AbhaCorrectedDetail(Payload):
    """Plan 06 review round 2 (Q-5): the sender corrected the ABHA on its order — WHICH identifier changed, never the
    value."""
    order_id: uuid.UUID
    number_changed: bool
    address_changed: bool
    #: Review round 3 (S-1): how many bindings the correction released (an unlinked binding replaced).
    bindings_released: Count | None = None


register_audit("order.abha_corrected", AbhaCorrectedDetail)

BindingReleaseReason = Literal["SENDER_CORRECTION", "ANOTHER_PERSONS_ABHA", "PATIENT_REPORTED", "SENDER_REPORTED",
                               "LAB_REPORTED"]


class AbhaBindingReleasedDetail(Payload):
    """Plan 06 review round 3 (S-1): the sender replaced an ABHA a code check bound, before anything was linked."""
    order_id: uuid.UUID
    reason_code: BindingReleaseReason
    bindings_released: Count
    care_contexts_marked: Count


class AbdmWrongAbhaDetail(Payload):
    """Plan 06 review round 3 (S-1): the operator marked an order's ABHA as the wrong person's — ids and counts only."""
    order_id: uuid.UUID
    reason_code: BindingReleaseReason
    care_context_ids: list[uuid.UUID] = Field(max_length=50)
    bindings_released: Count
    transfers_cancelled: Count


class AbdmClockSkewDetail(Payload):
    """Plan 06 review round 3 (T-3): host − database clock, in seconds, when an episode started or ended."""
    gap_seconds: float = Field(ge=-1e9, le=1e9)


register_audit("abha.binding_released", AbhaBindingReleasedDetail)
register_audit("abdm.wrong_abha_marked", AbdmWrongAbhaDetail)
register_audit("abdm.clock_skew_detected", AbdmClockSkewDetail)
register_audit("abdm.clock_skew_cleared", AbdmClockSkewDetail)


class TestNotPerformedDetail(Payload):
    """Round 1 (ruling O-1): which order, which catalogue test (an id), the reason code. Never the lab's note."""
    order_id: uuid.UUID
    test_id: uuid.UUID
    reason: Literal["SAMPLE_UNSUITABLE", "RECOLLECTION_NOT_POSSIBLE", "PATIENT_DID_NOT_RETURN", "TEST_UNAVAILABLE",
                    "OTHER"]


register_audit("test.not_performed", TestNotPerformedDetail)


class TestNotPerformedClearedDetail(Payload):
    """Round 2 (ruling D-4): the test was reported after all — ids only."""
    order_id: uuid.UUID
    test_id: uuid.UUID
    report_id: uuid.UUID


register_audit("test.not_performed_cleared", TestNotPerformedClearedDetail)


class ReportWithdrawnDetail(Payload):
    """Round 2 (ruling D-3): which report, the reason code. Never the lab's note."""
    order_id: uuid.UUID
    report_id: uuid.UUID
    reason: Literal["WRONG_PATIENT", "WRONG_ORDER", "WRONG_FILE", "DUPLICATE", "OTHER"]


register_audit("report.withdrawn", ReportWithdrawnDetail)


class AbhaPublishRequestedEvent(Payload):
    """Plan 04B (R-03, ruling R4B-11): the patient agreed; publish this report when ABDM is switched on (plan 06)."""
    order_id: uuid.UUID
    report_id: uuid.UUID


register_event("abha.publish_requested", AbhaPublishRequestedEvent)


class WebhookSecretCreatedDetail(Payload):
    secret_id: uuid.UUID


register_audit("webhook_secret.created", WebhookSecretCreatedDetail)


# =========================================================================== plan 07: money (ids, months, codes, paise)
from app.billing import models as _billing  # noqa: E402 — enums only; the Literals below are DERIVED (DONT-DO #56)

BillingMonth = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]
Paise = Annotated[int, Field(ge=0, le=10**13)]
LabPlanCode = Literal[tuple(p.value for p in _billing.LabPlan)]  # type: ignore[valid-type]


class PriceListLoadedDetail(Payload):
    version: Annotated[int, Field(ge=1, le=100_000)]
    effective_from: BillingMonth
    per_order_fee_enabled: bool


class PlanAssignedDetail(Payload):
    plan: LabPlanCode
    effective_from: BillingMonth
    trial_until: BillingMonth | None = None


register_audit("billing.price_list_loaded", PriceListLoadedDetail)
register_audit("billing.plan_assigned", PlanAssignedDetail)


DocumentKindCode = Literal[tuple(k.value for k in _billing.DocumentKind)]  # type: ignore[valid-type]
CreditNoteKindCode = Literal[tuple(k.value for k in _billing.CreditNoteKind)]  # type: ignore[valid-type]
WaiverReasonCode = Literal[tuple(r.value for r in _billing.WaiverReason)]  # type: ignore[valid-type]


class StatementIssuedDetail(Payload):
    statement_id: uuid.UUID
    lab_id: uuid.UUID
    billing_month: BillingMonth
    document_kind: DocumentKindCode
    total_paise: Paise
    credit_notes: Count


class CreditNoteIssuedDetail(Payload):
    credit_note_id: uuid.UUID
    against_statement_id: uuid.UUID
    credit_note_kind: CreditNoteKindCode
    total_paise: Paise


class WaiverIssuedDetail(Payload):
    credit_note_id: uuid.UUID
    against_statement_id: uuid.UUID
    amount_paise: Paise
    reason: WaiverReasonCode


class ReconciliationFailedDetail(Payload):
    lab_id: uuid.UUID
    billing_month: BillingMonth
    missing: Count
    extra: Count


register_audit("billing.statement_issued", StatementIssuedDetail)
register_audit("billing.credit_note_issued", CreditNoteIssuedDetail)
register_audit("billing.waiver_issued", WaiverIssuedDetail)
register_audit("billing.reconciliation_failed", ReconciliationFailedDetail)


class OrderFeeZeroedDetail(Payload):
    """Review round 1 (data M-6): the operator issued a lab-month with the per-order fee at ₹0 (the deployment no longer
    allows the fee its price list enabled). Ids and the month only."""
    lab_id: uuid.UUID
    billing_month: BillingMonth
    statement_id: uuid.UUID


register_audit("billing.order_fee_zeroed", OrderFeeZeroedDetail)


PaymentMethodCode = Literal[tuple(m.value for m in _billing.PaymentMethod)]  # type: ignore[valid-type]
ReversalReasonCode = Literal[tuple(r.value for r in _billing.PaymentReversalReason)]  # type: ignore[valid-type]


class PaymentRecordedDetail(Payload):
    """Never the payment reference."""
    payment_id: uuid.UUID
    amount_paise: Paise
    method: PaymentMethodCode


class PaymentReversedDetail(Payload):
    payment_id: uuid.UUID
    reverses_payment_id: uuid.UUID
    amount_paise: Paise
    reason: ReversalReasonCode


class TdsAwaitedRecordedDetail(Payload):
    """Review round 2 (spec M-5): "TDS deducted, certificate awaited" — the amount and the quarter, never a reference."""
    tds_awaited_id: uuid.UUID
    amount_paise: Paise
    financial_year: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}$")]
    quarter: Annotated[int, Field(ge=1, le=4)]


class TdsAwaitedCancelledDetail(Payload):
    """Review round 3 (N-3): the operator cancelled a TDS hold (a cancel row) — ids and the amount only."""
    tds_awaited_id: uuid.UUID
    cancel_id: uuid.UUID
    amount_paise: Paise


register_audit("billing.payment_recorded", PaymentRecordedDetail)
register_audit("billing.tds_awaited_cancelled", TdsAwaitedCancelledDetail)
register_audit("billing.tds_awaited_recorded", TdsAwaitedRecordedDetail)
register_audit("billing.payment_reversed", PaymentReversedDetail)


class BillingProfileChangedDetail(Payload):
    """Whether the lab has a GSTIN now — never the GSTIN."""
    gstin_set: bool


register_audit("billing.profile_changed", BillingProfileChangedDetail)



class WebhookDeliveryReplayedDetail(Payload):
    """Plan 07 (P7-25): which deliveries the member re-queued — ids only, at most 200."""
    count: Annotated[int, Field(ge=1, le=200)]
    delivery_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=200)]


register_audit("webhook.delivery_replayed", WebhookDeliveryReplayedDetail)


# =========================================================================== plan 06: the ABDM connector
#: The lab profile fields the operator may set (NAMES only, never the values: no hip name, no DPA reference).
AbdmProfileField = Literal["hip_name", "dpa_signed_on", "dpa_reference"]


class AbdmLabProfileUpdatedDetail(Payload):
    """P6-29: which lab, which readiness inputs changed — never the HFR id or the values."""
    member_id: uuid.UUID
    fields: Annotated[list[AbdmProfileField], Field(max_length=3)]


class AbdmBridgeCheckDetail(Payload):
    """P6-29: the bridge check ran — how many labs are now linked as HIP, how many changed."""
    labs_as_hip: Count
    labs_changed: Count


class AbdmRequestRefDetail(Payload):
    """P6-33: a ledger row queued by the operator (bridge URL) — its id only."""
    request_id: uuid.UUID


class AbdmRequestRetriedDetail(Payload):
    """P6-33: the operator re-sent a FAILED / NO_ANSWER request as a NEW row."""
    request_id: uuid.UUID
    new_request_id: uuid.UUID


class AbdmRequeuedWaitingDetail(Payload):
    """P6-30: ``abdm-requeue-waiting`` — how many publish requests were queued (optionally for one lab or order)."""
    queued: Count
    lab_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None


class AbhaVerifiedDetail(Payload):
    """P6-14: the ABHA of an order was verified — the order, the method and ABDM's KYC flag only (never the ABHA)."""
    order_id: uuid.UUID
    method: Literal["M1_ABHA_NUMBER_OTP", "M1_ABHA_ADDRESS_OTP", "DISCOVERY_LINK"]
    kyc_verified: bool | None = None


register_audit("abdm.lab_profile_updated", AbdmLabProfileUpdatedDetail)
register_audit("abdm.bridge_check_requested", AbdmBridgeCheckDetail)
register_audit("abdm.bridge_url_requested", AbdmRequestRefDetail)
register_audit("abdm.request_retried", AbdmRequestRetriedDetail)
register_audit("abdm.requeued_waiting", AbdmRequeuedWaitingDetail)
register_audit("abha.verified", AbhaVerifiedDetail)
