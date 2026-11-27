"""Order states (design §4.3) and THE transition table.

★ ONE TABLE. ``TRANSITIONS`` is the only list of allowed moves. The database holds the same list in the trigger
  ``orders_status_guard`` (migration 0029), so a writer that skips this module is refused too;
  ``tests/test_order_states.py`` proves the two agree on every pair.
★ DECLINED is a real state (stored, evented, sent by webhook) that immediately moves on to AWAITING_PATIENT_CHOICE in
  the same transaction: two events, one request.
★ A patient who moves an order away from a lab that has not accepted it yet (or a lab that became unavailable) goes
  SENT → AWAITING_PATIENT_CHOICE → SENT: the old lab is told it lost the order, the new one receives it.
★ Plan 04B drives SAMPLE_COLLECTED/IN_TESTING → REPORT_READY → COMPLETED through ``service.transition`` (the hook):
  a partial report → REPORT_READY, every test reported → COMPLETED (``app/results/service.py``).
"""

from __future__ import annotations

import enum

from app.errors import ApiError


class OrderStatus(enum.StrEnum):
    AWAITING_PATIENT_CHOICE = "AWAITING_PATIENT_CHOICE"
    AWAITING_PATIENT_CONFIRMATION = "AWAITING_PATIENT_CONFIRMATION"
    SENT = "SENT"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    SAMPLE_COLLECTED = "SAMPLE_COLLECTED"
    IN_TESTING = "IN_TESTING"
    REPORT_READY = "REPORT_READY"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    #: Plan 04B round 2 (ruling D-5): after the sample, every test was marked not performed and none reported. Terminal,
    #: not billable; the doctor and the patient are told.
    CLOSED_NOT_PERFORMED = "CLOSED_NOT_PERFORMED"


S = OrderStatus

TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    S.AWAITING_PATIENT_CHOICE: frozenset({S.SENT, S.CANCELLED, S.EXPIRED}),
    # "Decide later" from a doctor's suggestion: the patient declined it for now → choice.
    S.AWAITING_PATIENT_CONFIRMATION: frozenset({S.SENT, S.AWAITING_PATIENT_CHOICE, S.CANCELLED, S.EXPIRED}),
    # → AWAITING_PATIENT_CHOICE: the patient moves the order before the lab accepted it, or the lab became unavailable.
    S.SENT: frozenset({S.ACCEPTED, S.DECLINED, S.AWAITING_PATIENT_CHOICE, S.CANCELLED}),
    # → AWAITING_PATIENT_CHOICE: the lab RELEASES an accepted order it cannot do (before the sample; round 1, I3).
    S.ACCEPTED: frozenset({S.SAMPLE_COLLECTED, S.CANCELLED, S.AWAITING_PATIENT_CHOICE}),
    S.DECLINED: frozenset({S.AWAITING_PATIENT_CHOICE}),
    # A lab may report without a separate "in testing" step (plan 04B). → ACCEPTED: the sample must be taken again
    # ("recollection needed", round 1, I3).
    # → CLOSED_NOT_PERFORMED: no test could be done (ruling D-5, round 2).
    S.SAMPLE_COLLECTED: frozenset({S.IN_TESTING, S.REPORT_READY, S.ACCEPTED, S.CLOSED_NOT_PERFORMED}),
    S.IN_TESTING: frozenset({S.REPORT_READY, S.ACCEPTED, S.CLOSED_NOT_PERFORMED}),
    # → IN_TESTING / REPORT_READY: a report was WITHDRAWN as entered in error (ruling D-3, round 2) — back to testing
    # when no current report remains, back to REPORT_READY when a completed order has tests pending again.
    S.REPORT_READY: frozenset({S.COMPLETED, S.IN_TESTING}),
    S.COMPLETED: frozenset({S.REPORT_READY, S.IN_TESTING}),
    S.CANCELLED: frozenset(),
    S.EXPIRED: frozenset(),
    S.CLOSED_NOT_PERFORMED: frozenset(),
}

class OrderKind(enum.StrEnum):
    """What is being ordered (round 1, I4). Release 1: labs only; pharmacy and imaging are new kinds with their own
    transition tables, not new systems (design §1)."""
    LAB = "LAB"


#: One transition table per kind of order; the database trigger is keyed the same way.
TRANSITIONS_BY_KIND: dict[str, dict[OrderStatus, frozenset[OrderStatus]]] = {OrderKind.LAB.value: TRANSITIONS}

#: The states an order may START in (creation).
INITIAL = frozenset({S.AWAITING_PATIENT_CHOICE, S.AWAITING_PATIENT_CONFIRMATION, S.SENT})
#: Cancel: doctor/staff/patient/sender app, any time before SAMPLE_COLLECTED (design §4.1).
CANCELLABLE = frozenset(s for s, targets in TRANSITIONS.items() if S.CANCELLED in targets)
TERMINAL = frozenset(s for s, targets in TRANSITIONS.items() if not targets)
#: Round 2: closed for the lab's work (no report or mark changes it), but not terminal — a withdrawal reopens it.
FINISHED = TERMINAL | {S.COMPLETED}
#: Waiting for the patient (reminder and expiry timers apply).
AWAITING = frozenset({S.AWAITING_PATIENT_CHOICE, S.AWAITING_PATIENT_CONFIRMATION})
#: Plan 04B: the lab may report (or correct) results in these states.
REPORTABLE = frozenset({S.SAMPLE_COLLECTED, S.IN_TESTING, S.REPORT_READY})
#: Results exist (a RESULT link opens only these).
WITH_RESULTS = frozenset({S.REPORT_READY, S.COMPLETED})
#: The order is at a lab (it has a current lab, a chooser and a send).
AT_LAB = frozenset({S.SENT, S.ACCEPTED, S.SAMPLE_COLLECTED, S.IN_TESTING, S.REPORT_READY, S.COMPLETED,
                    S.CLOSED_NOT_PERFORMED})
#: After the sample: the results part of the order (the attention slot is recomputed for these, ruling D-7).
AFTER_SAMPLE = REPORTABLE | {S.COMPLETED, S.CLOSED_NOT_PERFORMED}
#: The patient may still choose or change the lab (a lab that has not accepted can be left).
PATIENT_MAY_CHOOSE = frozenset({S.AWAITING_PATIENT_CHOICE, S.AWAITING_PATIENT_CONFIRMATION, S.SENT})


#: Plan 04B round 3 (data C-2): the moves BACK from results to testing exist only for a withdrawal (ruling D-3). Any
#: other caller — e.g. a late "in testing" call from lab software — is refused here; the database checks the DATA
#: (migration 0040: no going back to testing while a report is current, COMPLETED → REPORT_READY only with a test
#: pending).
BACKWARD = frozenset({(S.REPORT_READY, S.IN_TESTING), (S.COMPLETED, S.IN_TESTING), (S.COMPLETED, S.REPORT_READY)})
WITHDRAWAL = "WITHDRAWAL"

#: Round 3: each lab action and the states it may START from (the from-state check every action must make).
ACTION_FROM = {
    "accept": frozenset({S.SENT}),
    "decline": frozenset({S.SENT}),
    "release": frozenset({S.ACCEPTED}),
    "sample-collected": frozenset({S.ACCEPTED, S.REPORT_READY}),   # REPORT_READY: a new sample after a partial report
    "in-testing": frozenset({S.SAMPLE_COLLECTED}),
    "recollection-needed": frozenset({S.SAMPLE_COLLECTED, S.IN_TESTING, S.REPORT_READY}),
    "not-performed": frozenset({S.SAMPLE_COLLECTED, S.IN_TESTING, S.REPORT_READY}),
}


def check_transition(current: OrderStatus, target: OrderStatus, kind: str = "LAB", *, via: str | None = None) -> None:
    """Against the table of the order's KIND (round 2): pharmacy/imaging get their own tables, never the lab's.
    Round 3: a BACKWARD move needs ``via=WITHDRAWAL``."""
    table = TRANSITIONS_BY_KIND[getattr(kind, "value", kind)]
    current = OrderStatus(current)
    if target not in table[current] or ((current, target) in BACKWARD and via != WITHDRAWAL):
        raise ApiError(409, "ORDER_STATE_CONFLICT",
                       f"An order that is {current.value} cannot become {target.value}", None)


def check_action(action: str, current: OrderStatus) -> None:
    if OrderStatus(current) not in ACTION_FROM[action]:
        raise ApiError(409, "ORDER_STATE_CONFLICT",
                       f"'{action}' is not possible for an order that is {OrderStatus(current).value}", None)


def trigger_sql(table: dict | None = None) -> str:
    """One kind's table as a PL/pgSQL CASE, for a migration (the test compares the database with Python)."""
    branches = []
    for source, targets in (table or TRANSITIONS).items():
        allowed = ", ".join(f"'{t.value}'" for t in sorted(targets))
        # A terminal state allows nothing: "IN ()" is a syntax error and "IN (NULL)" is NULL — which an IF NOT treats
        # as "allowed". Write false.
        branches.append(f"WHEN '{source.value}' THEN " + (f"NEW.status::text IN ({allowed})" if allowed else "false"))
    return "CASE OLD.status::text " + " ".join(branches) + " ELSE false END"


class ChoiceMode(enum.StrEnum):
    PATIENT_CHOSE_IN_CLINIC = "PATIENT_CHOSE_IN_CLINIC"   # ① staff record the lab the patient named
    DOCTOR_PRESELECTED = "DOCTOR_PRESELECTED"             # ② the doctor suggests; the patient agrees or changes
    ASK_PATIENT = "ASK_PATIENT"                           # ③ the patient chooses through the link
    PATIENT_CODE_AT_LAB = "PATIENT_CODE_AT_LAB"           # ③ "decide later": the code redeemed at a lab


class ChosenBy(enum.StrEnum):
    PATIENT = "PATIENT"
    DOCTOR_WITH_PATIENT_AGREEMENT = "DOCTOR_WITH_PATIENT_AGREEMENT"
    PATIENT_AT_LAB_WITH_CODE = "PATIENT_AT_LAB_WITH_CODE"


class ChoiceEvidence(enum.StrEnum):
    """What proves the patient's choice or agreement (design §4.4)."""
    CLINIC_RECORDED_PATIENT_CHOICE = "CLINIC_RECORDED_PATIENT_CHOICE"        # ① the signed-in staff / declared actor
    CLINIC_RECORDED_PATIENT_AGREEMENT = "CLINIC_RECORDED_PATIENT_AGREEMENT"  # ②a the "patient agreed" tick
    PATIENT_LINK_OTP = "PATIENT_LINK_OTP"                                    # ②b/③ the patient, link + OTP
    LAB_CODE_OTP = "LAB_CODE_OTP"                                            # code + the patient's OTP at the lab
    #: Plan 05 (P5-9): the patient side chose in its family app; the app's declared actor is the evidence.
    APP_RECORDED_PATIENT_CHOICE = "APP_RECORDED_PATIENT_CHOICE"


#: (choice mode, chosen by, evidence) combinations a send may have — the database CHECK ``ck_order_sends_choice``.
ALLOWED_CHOICES = frozenset({
    (ChoiceMode.PATIENT_CHOSE_IN_CLINIC, ChosenBy.PATIENT, ChoiceEvidence.CLINIC_RECORDED_PATIENT_CHOICE),
    (ChoiceMode.DOCTOR_PRESELECTED, ChosenBy.DOCTOR_WITH_PATIENT_AGREEMENT,
     ChoiceEvidence.CLINIC_RECORDED_PATIENT_AGREEMENT),
    (ChoiceMode.DOCTOR_PRESELECTED, ChosenBy.DOCTOR_WITH_PATIENT_AGREEMENT, ChoiceEvidence.PATIENT_LINK_OTP),
    (ChoiceMode.DOCTOR_PRESELECTED, ChosenBy.PATIENT, ChoiceEvidence.PATIENT_LINK_OTP),
    (ChoiceMode.ASK_PATIENT, ChosenBy.PATIENT, ChoiceEvidence.PATIENT_LINK_OTP),
    (ChoiceMode.PATIENT_CODE_AT_LAB, ChosenBy.PATIENT_AT_LAB_WITH_CODE, ChoiceEvidence.LAB_CODE_OTP),
    # Plan 05 (P5-9): ③ chosen in the family app — design §4.2 "lab choice is always ③".
    (ChoiceMode.ASK_PATIENT, ChosenBy.PATIENT, ChoiceEvidence.APP_RECORDED_PATIENT_CHOICE),
})


def choice_check_sql() -> str:
    rows = " OR ".join(f"(choice_mode = '{m.value}' AND chosen_by = '{b.value}' AND evidence = '{e.value}')"
                       for m, b, e in sorted(ALLOWED_CHOICES))
    return (f"({rows}) AND ((evidence IN ('PATIENT_LINK_OTP', 'LAB_CODE_OTP')) = (evidence_ref IS NOT NULL))")


class Relationship(enum.StrEnum):
    """Plan 05 (P5-4): the patient's relationship to the family app's account holder (the app attests it)."""
    SELF = "SELF"
    CHILD = "CHILD"
    PARENT = "PARENT"
    SPOUSE = "SPOUSE"
    SIBLING = "SIBLING"
    GRANDPARENT = "GRANDPARENT"
    GRANDCHILD = "GRANDCHILD"
    OTHER_FAMILY = "OTHER_FAMILY"


class ConsentBasis(enum.StrEnum):
    """Plan 05 (P5-4, DPDP s.9): on what basis the account holder orders for the patient (the app attests it)."""
    SELF = "SELF"
    PARENT_OR_GUARDIAN_OF_MINOR = "PARENT_OR_GUARDIAN_OF_MINOR"
    ADULT_PATIENT_AGREED = "ADULT_PATIENT_AGREED"
    LAWFUL_GUARDIAN_OF_ADULT = "LAWFUL_GUARDIAN_OF_ADULT"


class Urgency(enum.StrEnum):
    ROUTINE = "ROUTINE"
    URGENT = "URGENT"


class Sex(enum.StrEnum):
    FEMALE = "FEMALE"
    MALE = "MALE"
    OTHER = "OTHER"


class Door(enum.StrEnum):
    API = "API"                  # an API key
    DASHBOARD = "DASHBOARD"      # a signed-in dashboard user
    PATIENT_LINK = "PATIENT_LINK"
    SYSTEM = "SYSTEM"            # the worker (timers, unavailable labs)


class EventKind(enum.StrEnum):
    STATUS_CHANGED = "STATUS_CHANGED"
    REMINDER_SENT = "REMINDER_SENT"
    NOT_ACCEPTED_ALERT = "NOT_ACCEPTED_ALERT"
    CODE_ISSUED = "CODE_ISSUED"
    STALL_ALERT = "STALL_ALERT"  # round 1, I3(c): accepted, no progress; plan 04B: sample taken, no full report
    # ---- plan 04B: results (status unchanged by these; a report that changes the status ALSO writes STATUS_CHANGED)
    REPORT_ADDED = "REPORT_ADDED"
    REPORT_CORRECTED = "REPORT_CORRECTED"
    CRITICAL_RESULT = "CRITICAL_RESULT"
    CRITICAL_ACKNOWLEDGED = "CRITICAL_ACKNOWLEDGED"
    CRITICAL_ESCALATED = "CRITICAL_ESCALATED"
    #: A new sample for the PENDING tests after a partial report (ruling R4B-7): REPORT_READY stays.
    RECOLLECTION_REQUESTED = "RECOLLECTION_REQUESTED"
    #: Round 1 (ruling O-1): the lab could not perform a test; the order completes when every test is done or not.
    TEST_NOT_PERFORMED = "TEST_NOT_PERFORMED"
    #: Round 1 (spec I-4): the escalation could reach nobody — recorded, retried, shown to the lab and the operator.
    CRITICAL_UNREACHED = "CRITICAL_UNREACHED"
    #: Round 2 (ruling D-3): the lab withdrew a report entered in error; its tests are pending again.
    REPORT_WITHDRAWN = "REPORT_WITHDRAWN"
    #: Round 2 (ruling D-4): a test marked not performed was reported after all.
    NOT_PERFORMED_CLEARED = "NOT_PERFORMED_CLEARED"
    #: Round 2 (ruling D-7): the new sample asked for after a partial report was collected (no status change).
    SAMPLE_RECOLLECTED = "SAMPLE_RECOLLECTED"
    #: Plan 05 review round 1 (data M-1): the reminder was due but HELD by the per-phone ceiling — no text went (the
    #: app's flag is raised as for a sent one; the morning summary covers it).
    REMINDER_HELD = "REMINDER_HELD"
    #: Review round 3 (J-1): the family app's cancel went through at its daily text budget WITHOUT its "cancelled" text
    #: (reason APP_TEXT_BUDGET). Ids only; the holder's link page shows the order as cancelled.
    TEXT_SUPPRESSED = "TEXT_SUPPRESSED"


class EventReason(enum.StrEnum):
    LAB_DECLINED = "LAB_DECLINED"
    PATIENT_CHANGED_LAB = "PATIENT_CHANGED_LAB"
    LAB_UNAVAILABLE = "LAB_UNAVAILABLE"
    DECIDED_LATER = "DECIDED_LATER"
    CANCELLED_BY_SENDER = "CANCELLED_BY_SENDER"
    CANCELLED_BY_PATIENT = "CANCELLED_BY_PATIENT"
    NO_CHOICE_IN_TIME = "NO_CHOICE_IN_TIME"
    NOT_ACCEPTED_IN_TIME = "NOT_ACCEPTED_IN_TIME"
    LAB_RELEASED = "LAB_RELEASED"                # round 1, I3(a)
    RECOLLECTION_NEEDED = "RECOLLECTION_NEEDED"  # round 1, I3(b)
    LAB_DID_NOT_RESPOND = "LAB_DID_NOT_RESPOND"  # round 1: SENT and ignored past ORDER_SENT_RETURN_AFTER_HOURS
    NO_REPORT_IN_TIME = "NO_REPORT_IN_TIME"      # plan 04B: sample taken, no complete report in time (R4B-12)
    APP_TEXT_BUDGET = "APP_TEXT_BUDGET"          # review round 3 (J-1): the family app's daily texts to this phone


class SendEnd(enum.StrEnum):
    """Why an order stopped being at a lab before the lab finished it."""
    DECLINED = "DECLINED"
    PATIENT_CHANGED_LAB = "PATIENT_CHANGED_LAB"
    LAB_UNAVAILABLE = "LAB_UNAVAILABLE"
    CANCELLED = "CANCELLED"
    RELEASED = "RELEASED"
    LAB_DID_NOT_RESPOND = "LAB_DID_NOT_RESPOND"


class DeclineReason(enum.StrEnum):
    TEST_NOT_AVAILABLE = "TEST_NOT_AVAILABLE"
    NO_CAPACITY = "NO_CAPACITY"
    CANNOT_COLLECT_SAMPLE = "CANNOT_COLLECT_SAMPLE"
    OTHER = "OTHER"


class CancelReason(enum.StrEnum):
    PATIENT_REQUEST = "PATIENT_REQUEST"
    ORDERED_IN_ERROR = "ORDERED_IN_ERROR"
    DUPLICATE = "DUPLICATE"
    OTHER = "OTHER"


class Attention(enum.StrEnum):
    """Why an order needs the clinic's attention (shown on its list; the web plan draws the banner)."""
    AWAITING_PATIENT_TOO_LONG = "AWAITING_PATIENT_TOO_LONG"
    NOT_ACCEPTED_IN_TIME = "NOT_ACCEPTED_IN_TIME"
    LAB_DECLINED = "LAB_DECLINED"
    LAB_UNAVAILABLE = "LAB_UNAVAILABLE"
    LAB_RELEASED = "LAB_RELEASED"
    RECOLLECTION_NEEDED = "RECOLLECTION_NEEDED"
    ACCEPTED_NO_PROGRESS = "ACCEPTED_NO_PROGRESS"
    LAB_DID_NOT_RESPOND = "LAB_DID_NOT_RESPOND"
    #: Round 2: the worker failed to handle this order's timer TIMER_MAX_FAILURES times; retried on a backoff.
    TIMER_FAILED = "TIMER_FAILED"
    # ---- plan 04B
    CRITICAL_RESULT = "CRITICAL_RESULT"    # a critical result not yet acknowledged (the alert row is the truth)
    REPORT_OVERDUE = "REPORT_OVERDUE"      # sample taken, no complete report in time
    REPORT_CORRECTED = "REPORT_CORRECTED"  # the lab corrected a report: look at the new version
    TEST_NOT_PERFORMED = "TEST_NOT_PERFORMED"  # round 1 (O-1): a test could not be performed
    REPORT_WITHDRAWN = "REPORT_WITHDRAWN"      # round 2 (D-3): a report was withdrawn as entered in error
    LATE_RESULT = "LATE_RESULT"                # round 3 (E-6): a result arrived after the order completed


class ReleaseReason(enum.StrEnum):
    """Why a lab gives back an order it accepted (round 1, I3a)."""
    CANNOT_COLLECT_SAMPLE = "CANNOT_COLLECT_SAMPLE"
    TEST_NOT_AVAILABLE = "TEST_NOT_AVAILABLE"
    NO_CAPACITY = "NO_CAPACITY"
    PATIENT_DID_NOT_ATTEND = "PATIENT_DID_NOT_ATTEND"
    OTHER = "OTHER"


class RecollectionReason(enum.StrEnum):
    """Why the sample must be taken again (round 1, I3b)."""
    SAMPLE_INSUFFICIENT = "SAMPLE_INSUFFICIENT"
    SAMPLE_HAEMOLYSED = "SAMPLE_HAEMOLYSED"
    SAMPLE_CLOTTED = "SAMPLE_CLOTTED"
    SAMPLE_DAMAGED = "SAMPLE_DAMAGED"
    WRONG_CONTAINER = "WRONG_CONTAINER"
    OTHER = "OTHER"


class TriState(enum.StrEnum):
    YES = "YES"
    NO = "NO"
    UNKNOWN = "UNKNOWN"


class Pregnancy(enum.StrEnum):
    YES = "YES"
    NO = "NO"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"
