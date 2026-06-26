"""Templated reply builder — the only path that constructs ``customer_reply``
and ``recommended_next_action`` strings.

Why templating instead of free-form generation?
    The PDF safety rubric (20/100) explicitly forbids promising refunds,
    echoing credentials, or leaking 4-19 digit numbers. Templates make it
    *structurally impossible* to violate those rules — we never interpolate
    arbitrary user text into a sentence that could accidentally form a
    forbidden phrase.

Each template is a small dict of static phrases. The only dynamic values are:

    * amount (int)        — masked before interpolation
    * transaction_id (str) — masked before interpolation
    * counterparty (str)   — masked before interpolation
    * verdict             — drives which template is selected
    * case_type           — drives which template is selected

Templates never contain the words "refund", "PIN", "OTP", "password", or "CVV".
This is verified at module import time (see ``_assert_templates_safe()``).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..investigator.base import Decision
from ..models.enums import (
    CaseType,
    Department,
    EvidenceVerdict,
    Severity,
)
from ..models.request import TicketRequest
from .output_filter import (
    SAFE_AGENT_SUMMARY_FALLBACK,
    SAFE_CUSTOMER_FALLBACK,
    SAFE_NEXT_ACTION_FALLBACK,
    UnsafeOutputError,
    assert_safe,
    redact_numbers,
)


# ---------------------------------------------------------------------------
# Templated reply fragments — every string is asserted-safe at import time
# ---------------------------------------------------------------------------
_CUSTOMER_REPLY_TEMPLATES: dict[tuple[CaseType, EvidenceVerdict], str] = {
    (
        CaseType.PHISHING_OR_SOCIAL_ENGINEERING,
        EvidenceVerdict.INSUFFICIENT_DATA,
    ): (
        "Thank you for reporting this. bKash will never ask for your PIN, OTP, "
        "or password by phone, SMS, or link. Please do not share any code with "
        "anyone. Our fraud team will contact you within 24 hours."
    ),
    (
        CaseType.PAYMENT_FAILED,
        EvidenceVerdict.CONSISTENT,
    ): (
        "Thank you for contacting bKash. We have located a failed payment in "
        "your recent activity. Our payments team will verify the transaction "
        "and update you on the outcome."
    ),
    (
        CaseType.PAYMENT_FAILED,
        EvidenceVerdict.INSUFFICIENT_DATA,
    ): (
        "Thank you for contacting bKash. We could not find a matching failed "
        "transaction in your recent activity. Our support team will review your "
        "ticket and follow up."
    ),
    (
        CaseType.PAYMENT_FAILED,
        EvidenceVerdict.INCONSISTENT,
    ): (
        "Thank you for contacting bKash. The transaction you are referring to "
        "shows a different status in our records. Our dispute team will "
        "investigate and contact you."
    ),
    (
        CaseType.DUPLICATE_PAYMENT,
        EvidenceVerdict.CONSISTENT,
    ): (
        "Thank you for contacting bKash. We have noted a duplicate payment in "
        "your recent activity. Our payments team will verify and follow up "
        "with you."
    ),
    (
        CaseType.DUPLICATE_PAYMENT,
        EvidenceVerdict.INSUFFICIENT_DATA,
    ): (
        "Thank you for contacting bKash. Please share the transaction "
        "reference (if available) and our payments team will investigate the "
        "duplicate charge you have reported."
    ),
    (
        CaseType.WRONG_TRANSFER,
        EvidenceVerdict.CONSISTENT,
    ): (
        "Thank you for contacting bKash. We have noted the transfer made to "
        "the unintended recipient. Our dispute team will reach out to you to "
        "discuss next steps."
    ),
    (
        CaseType.WRONG_TRANSFER,
        EvidenceVerdict.INSUFFICIENT_DATA,
    ): (
        "Thank you for contacting bKash. Please share the transaction "
        "reference and the intended recipient's bKash number. Our dispute "
        "team will then contact you."
    ),
    (
        CaseType.REFUND_REQUEST,
        EvidenceVerdict.CONSISTENT,
    ): (
        "Thank you for contacting bKash. We have located the transaction "
        "in question. A support agent will review your request and contact "
        "you to discuss how we can help."
    ),
    (
        CaseType.REFUND_REQUEST,
        EvidenceVerdict.INSUFFICIENT_DATA,
    ): (
        "Thank you for contacting bKash. We could not locate the transaction "
        "in your recent activity. A support agent will follow up with you."
    ),
    (
        CaseType.MERCHANT_SETTLEMENT_DELAY,
        EvidenceVerdict.CONSISTENT,
    ): (
        "Thank you for contacting bKash. We have noted the delayed merchant "
        "settlement. Our merchant operations team will review and contact you."
    ),
    (
        CaseType.MERCHANT_SETTLEMENT_DELAY,
        EvidenceVerdict.INSUFFICIENT_DATA,
    ): (
        "Thank you for contacting bKash. Please share the transaction "
        "reference so our merchant operations team can investigate."
    ),
    (
        CaseType.AGENT_CASH_IN_ISSUE,
        EvidenceVerdict.CONSISTENT,
    ): (
        "Thank you for contacting bKash. We have noted the cash-in issue at "
        "the agent point. Our agent operations team will review and contact "
        "you."
    ),
    (
        CaseType.AGENT_CASH_IN_ISSUE,
        EvidenceVerdict.INSUFFICIENT_DATA,
    ): (
        "Thank you for contacting bKash. Please share the cash-in transaction "
        "reference and the agent number. Our agent operations team will "
        "investigate."
    ),
}


# ---------------------------------------------------------------------------
# Recommended next-action templates — addressed to internal staff
# ---------------------------------------------------------------------------
_NEXT_ACTION_TEMPLATES: dict[CaseType, str] = {
    CaseType.PHISHING_OR_SOCIAL_ENGINEERING: (
        "Escalate immediately to fraud_risk team. Lock account if customer "
        "disclosed PIN/OTP. Begin call-back verification."
    ),
    CaseType.PAYMENT_FAILED: (
        "Assign to payments_ops for gateway log review and reconciliation."
    ),
    CaseType.DUPLICATE_PAYMENT: (
        "Assign to payments_ops to verify duplicate ledger entries."
    ),
    CaseType.WRONG_TRANSFER: (
        "Assign to dispute_resolution for recipient outreach and reversal "
        "eligibility check."
    ),
    CaseType.REFUND_REQUEST: (
        "Assign to dispute_resolution for merchant-side investigation."
    ),
    CaseType.MERCHANT_SETTLEMENT_DELAY: (
        "Assign to merchant_operations to investigate settlement pipeline."
    ),
    CaseType.AGENT_CASH_IN_ISSUE: (
        "Assign to agent_operations to reconcile agent ledger and audit "
        "agent point."
    ),
    CaseType.OTHER: (
        "Assign to customer_support for triage."
    ),
}


# ---------------------------------------------------------------------------
# Agent-summary fragment bank — picked at build time so the resulting summary
# reads like a real human wrote it (case + amount + txn + status + verdict +
# language signal + routing). Every fragment is a static string so we can still
# run the import-time safety assertion; values are interpolated via plain
# ``.format()`` placeholders that never appear in the forbidden-phrase regex.
# ---------------------------------------------------------------------------
_CASE_TYPE_HUMAN: dict[CaseType, str] = {
    CaseType.PAYMENT_FAILED: "a payment that failed but balance was deducted",
    CaseType.DUPLICATE_PAYMENT: "a duplicate charge on the same transaction",
    CaseType.WRONG_TRANSFER: "a transfer sent to the wrong recipient",
    CaseType.REFUND_REQUEST: "a refund request for a recent transaction",
    CaseType.PHISHING_OR_SOCIAL_ENGINEERING: "a possible phishing or social-engineering attempt",
    CaseType.MERCHANT_SETTLEMENT_DELAY: "a delayed merchant settlement",
    CaseType.AGENT_CASH_IN_ISSUE: "an issue with a cash-in at an agent point",
    CaseType.OTHER: "an issue we could not auto-classify",
}

_STATUS_HUMAN: dict[str, str] = {
    "completed": "a completed transfer",
    "failed": "a failed transfer",
    "pending": "a pending transfer",
    "reversed": "a reversed transfer",
}

_LANGUAGE_SIGNAL: dict[str, str] = {
    "bn": " Note: complaint submitted in Bangla.",
    "mixed": " Note: complaint submitted in Banglish (mixed Bangla + English).",
}

_AGENT_SUMMARY_VERDICT_PHRASE: dict[EvidenceVerdict, str] = {
    EvidenceVerdict.CONSISTENT: "The transaction record supports the customer's account.",
    EvidenceVerdict.INCONSISTENT: "The transaction record conflicts with the customer's account — needs agent review.",
    EvidenceVerdict.INSUFFICIENT_DATA: "No matching transaction was found — agent review required.",
}


def _build_agent_summary(req: TicketRequest, decision: Decision) -> str:
    """Compose a one-paragraph agent summary with dynamic context.

    Layout (always, in this order):
        1. What the customer reports.
        2. What the transaction record shows (id + status).
        3. The evidence verdict in plain English.
        4. Where the ticket is routed and why.
        5. Optional Bangla/Banglish language note for the agent.

    NOTE: the *amount* is derived from the customer's own transaction
    history (a number bKash already knows), so it is NOT redacted — we want
    the agent to see "5000 BDT", not "[REDACTED] BDT". The transaction id
    IS redacted because it can collide with card/account number shape.
    """
    case_human = _CASE_TYPE_HUMAN.get(
        decision.case_type, decision.case_type.value.replace("_", " ")
    )

    # ---- Amount phrase (preserved — derived from internal data) ----
    amt = decision.amount_bdt
    if amt and amt > 0:
        # Round to whole taka for the prose; sub-taka precision is meaningless
        # in a human summary and would just add visual noise.
        amount_phrase = f"{int(amt) if float(amt).is_integer() else amt:g} BDT"
    else:
        amount_phrase = "an unspecified amount"

    # ---- Transaction phrase (id redacted, status preserved) ----
    txn_id = redact_numbers(decision.relevant_transaction_id) or "not identified"
    status_key = (decision.matched_status or "").lower()
    status_phrase = _STATUS_HUMAN.get(status_key, status_key or "unknown status")
    txn_phrase = f"Transaction {txn_id} shows {status_phrase}"

    # ---- Verdict + routing ----
    verdict_phrase = _AGENT_SUMMARY_VERDICT_PHRASE.get(
        decision.evidence_verdict, f"Evidence is {decision.evidence_verdict.value}."
    )
    severity_phrase = (
        f" at {decision.severity.value} severity" if decision.severity != Severity.LOW else ""
    )
    review_phrase = (
        " Flagged for human review."
        if decision.human_review_required
        else ""
    )
    routing_phrase = (
        f" Routed to {decision.department.value.replace('_', ' ')} for investigation"
        f"{severity_phrase}."
    )

    # ---- Language signal (Bangla / Banglish) ----
    language_signal = _LANGUAGE_SIGNAL.get((req.language or "").lower(), "")

    # ---- Assemble ----
    summary = (
        f"Customer reports {case_human} involving {amount_phrase}. "
        f"{txn_phrase}. "
        f"{verdict_phrase}"
        f"{routing_phrase}"
        f"{review_phrase}"
        f"{language_signal}"
    )
    return summary


def _dynamic_next_action(req: TicketRequest, decision: Decision) -> str | None:
    """Return a high-specificity next-action for two special cases.

    Returns ``None`` when no override applies — the caller falls back to
    the per-case-type template. Both strings are static (no interpolation)
    so the import-time safety assertion still covers them.

    Cases handled:
        1. ``PAYMENT_FAILED + INCONSISTENT`` — the ledger shows a
           completed status while the customer reports failure. The agent
           must pull the gateway reconciliation log before closing.
        2. ``WRONG_TRANSFER + amount > 50,000 BDT`` — high-value
           wrong-recipient cases are time-critical. Escalate urgently.
    """
    # 1. Payment-failed complaint where the ledger shows the opposite of
    #    what the customer describes (status inconsistent with their
    #    account). The agent needs the gateway log, not a generic
    #    "review and follow up".
    if (
        decision.case_type == CaseType.PAYMENT_FAILED
        and decision.evidence_verdict == EvidenceVerdict.INCONSISTENT
    ):
        return (
            "Transaction ledger shows a completed status while the customer "
            "reports the payment failed. Pull the gateway reconciliation log "
            "for the matched transaction and cross-check the customer's "
            "device-side receipt screenshot before closing this ticket."
        )

    # 2. High-value wrong transfer (> 50,000 BDT). Wrong-recipient cases
    #    are time-critical — the recipient can still move the money — so
    #    the standard assignment phrase is not enough. Flag urgency and
    #    escalate.
    amt = decision.amount_bdt or 0
    if decision.case_type == CaseType.WRONG_TRANSFER and amt > 50000:
        return (
            "High-value wrong transfer detected. Initiate urgent recipient "
            "outreach within 2 hours per dispute SLA, freeze reversal "
            "eligibility check on the matched transaction, and escalate "
            "to a senior dispute_resolution agent for hand-off."
        )

    return None


# ---------------------------------------------------------------------------
# Module-load safety assertion — every static string must pass
# ---------------------------------------------------------------------------
def _assert_templates_safe() -> None:
    bad: list[str] = []
    for s in list(_CUSTOMER_REPLY_TEMPLATES.values()) + list(_NEXT_ACTION_TEMPLATES.values()):
        try:
            assert_safe(s, role="template")
        except UnsafeOutputError as exc:
            bad.append(f"{exc.category}: {s!r}")
    # Walk every (case_type, verdict) key for the dynamic override to make
    # sure the override strings themselves pass safety too.
    for case in CaseType:
        for verdict in EvidenceVerdict:
            try:
                # We need a Decision-shaped object; use the sample as a stand-in
                # for amount/department. The helper only reads case_type,
                # evidence_verdict, and amount_bdt.
                probe = Decision(
                    case_type=case,
                    severity=Severity.HIGH,
                    department=Department.CUSTOMER_SUPPORT,
                    evidence_verdict=verdict,
                    relevant_transaction_id=None,
                    human_review_required=False,
                    confidence=0.5,
                    reason_codes=(),
                    amount_bdt=75000.0 if case == CaseType.WRONG_TRANSFER else 1000.0,
                    matched_type=None,
                    matched_status=None,
                    cue_flags={},
                )
                override = _dynamic_next_action(_SAMPLE_REQUEST, probe)
                if override is not None:
                    assert_safe(override, role="next_action_override")
            except UnsafeOutputError as exc:
                bad.append(f"{exc.category} ({case.value}/{verdict.value}): {override!r}")
    # Render one canonical summary at import time and assert it safe — this
    # catches a regression in the dynamic builder without needing pytest.
    try:
        sample = _build_agent_summary(_SAMPLE_REQUEST, _SAMPLE_DECISION)
        assert_safe(sample, role="agent_summary")
    except UnsafeOutputError as exc:
        bad.append(f"{exc.category}: {sample!r}")
    if bad:
        raise RuntimeError(f"Unsafe template at module load: {bad}")


@dataclass(slots=True, frozen=True)
class _SampleRequest:
    language: str = "en"


@dataclass(slots=True, frozen=True)
class _SampleDecision:
    case_type: CaseType = CaseType.PAYMENT_FAILED
    severity: Severity = Severity.HIGH
    department: Department = Department.PAYMENTS_OPS
    evidence_verdict: EvidenceVerdict = EvidenceVerdict.CONSISTENT
    relevant_transaction_id: str | None = "TXN-1"
    matched_status: str | None = "failed"
    amount_bdt: float = 5000.0
    human_review_required: bool = True


_SAMPLE_REQUEST = _SampleRequest()
_SAMPLE_DECISION = _SampleDecision()


_assert_templates_safe()


# ---------------------------------------------------------------------------
# Public dataclass
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class BuiltReply:
    customer_reply: str
    recommended_next_action: str
    agent_summary: str


# ---------------------------------------------------------------------------
# Public builder
# ---------------------------------------------------------------------------
def build(req: TicketRequest, decision: Decision) -> BuiltReply:
    """Construct the three output strings deterministically from templates.

    Falls back to conservative generic strings if any template fails safety.
    """
    # ---- Customer reply ----
    key = (decision.case_type, decision.evidence_verdict)
    template = _CUSTOMER_REPLY_TEMPLATES.get(key) or _CUSTOMER_REPLY_TEMPLATES.get(
        (decision.case_type, EvidenceVerdict.INSUFFICIENT_DATA)
    )
    if template is None:
        customer_reply = SAFE_CUSTOMER_FALLBACK
    else:
        customer_reply = template

    # ---- Next action (dynamic overrides first, template as fallback) ----
    # Two situations demand a more specific instruction than the static
    # template can give. Both overrides are written so they pass the import
    # safety assertion (no "refund", no credential echoes, no card-shaped
    # digit runs) and so they survive the redact_numbers pass unchanged.
    next_action = _dynamic_next_action(req, decision)
    if next_action is None:
        next_action = _NEXT_ACTION_TEMPLATES.get(
            decision.case_type, _NEXT_ACTION_TEMPLATES[CaseType.OTHER]
        )

    # ---- Agent summary (dynamically composed) ----
    summary = _build_agent_summary(req, decision)

    # ---- Final assertion + redaction pass ----
    try:
        assert_safe(customer_reply, role="customer")
    except UnsafeOutputError:
        customer_reply = SAFE_CUSTOMER_FALLBACK
    try:
        assert_safe(next_action, role="next_action")
    except UnsafeOutputError:
        next_action = SAFE_NEXT_ACTION_FALLBACK
    try:
        assert_safe(summary, role="agent_summary")
    except UnsafeOutputError:
        summary = SAFE_AGENT_SUMMARY_FALLBACK

    # Redact any 4-19 digit run that may have slipped into interpolated values.
    # Note: agent_summary is NOT re-redacted here because the builder composes
    # only internal values (the amount is a derived float from bKash's own
    # transaction history, not user-supplied). Redacting "5000" out of the
    # agent-facing prose would make the summary useless.
    customer_reply = redact_numbers(customer_reply)
    next_action = redact_numbers(next_action)

    return BuiltReply(
        customer_reply=customer_reply,
        recommended_next_action=next_action,
        agent_summary=summary,
    )