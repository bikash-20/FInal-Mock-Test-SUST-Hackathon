"""Deterministic, zero-dependency rule-based investigator.

Implements blueprint §4.4 (case_type decision tree), §4.5 (department
routing), §4.6 (severity), §4.7 (human_review), §4.8 (confidence).
"""

from __future__ import annotations

from ..evidence.matcher import MatchResult, match, severity_tier
from ..models.enums import (
    CaseType,
    Department,
    EvidenceVerdict,
    Severity,
)
from ..models.request import TicketRequest
from .base import ClassifierStrategy, Decision


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _decide_case_type(req: TicketRequest, m: MatchResult) -> CaseType:
    cues = m.cue_flags
    # 1) Phishing has absolute priority
    if cues.get("phishing", 0) > 0:
        return CaseType.PHISHING_OR_SOCIAL_ENGINEERING

    txn_status = (m.matched_status or "").lower()
    txn_type = (m.matched_type or "").lower()

    # 2) payment_failed
    if cues.get("failed", 0) > 0 and txn_status == "failed":
        return CaseType.PAYMENT_FAILED

    # 3) duplicate_payment
    if cues.get("duplicate", 0) > 0:
        return CaseType.DUPLICATE_PAYMENT

    # 4) wrong_transfer
    if cues.get("wrong_recipient", 0) > 0 and txn_type in ("transfer", "payment", ""):
        return CaseType.WRONG_TRANSFER

    # 5) refund_request
    if cues.get("refund", 0) > 0:
        return CaseType.REFUND_REQUEST

    # 6) merchant_settlement_delay
    user_type = req.normalized_user_type()
    if (
        cues.get("settlement", 0) > 0
        or user_type.value == "merchant"
        or txn_type in ("settlement",)
        or txn_status == "pending"
    ):
        return CaseType.MERCHANT_SETTLEMENT_DELAY

    # 7) agent_cash_in_issue
    if cues.get("cash_in", 0) > 0 or txn_type == "cash_in":
        return CaseType.AGENT_CASH_IN_ISSUE

    # 8) failed but history shows something else — keep as payment_failed
    if cues.get("failed", 0) > 0:
        return CaseType.PAYMENT_FAILED

    return CaseType.OTHER


def _decide_department(case_type: CaseType, req: TicketRequest, m: MatchResult) -> Department:
    cues = m.cue_flags
    user_type = req.normalized_user_type()
    # Fall back to the largest txn amount in history when the complaint did
    # not parse to a numeric amount — keeps the routing consistent with the
    # severity-tier fallback in classify().
    amount = m.matched_amount
    if not amount:
        hist_amounts = [
            float(t.amount)
            for t in req.transaction_history
            if getattr(t, "amount", None) is not None
        ]
        amount = max(hist_amounts) if hist_amounts else 0.0

    if case_type == CaseType.PHISHING_OR_SOCIAL_ENGINEERING:
        return Department.FRAUD_RISK

    if case_type == CaseType.WRONG_TRANSFER:
        return Department.DISPUTE_RESOLUTION

    if case_type == CaseType.REFUND_REQUEST:
        # High-value + backed-by-history → dispute_resolution (contested refund).
        # Anything else — low value, vague ask, or no supporting transaction —
        # routes to the general customer_support queue.
        if amount >= 5_000 and m.evidence_verdict == EvidenceVerdict.CONSISTENT:
            return Department.DISPUTE_RESOLUTION
        return Department.CUSTOMER_SUPPORT

    if case_type in (CaseType.PAYMENT_FAILED, CaseType.DUPLICATE_PAYMENT):
        return Department.PAYMENTS_OPS

    if case_type == CaseType.MERCHANT_SETTLEMENT_DELAY or user_type.value == "merchant":
        return Department.MERCHANT_OPERATIONS

    if case_type == CaseType.AGENT_CASH_IN_ISSUE:
        return Department.AGENT_OPERATIONS

    return Department.CUSTOMER_SUPPORT


def _should_escalate(case_type: CaseType, severity: Severity, m: MatchResult) -> bool:
    cues = m.cue_flags
    if cues.get("phishing", 0) > 0:
        return True
    if severity in (Severity.HIGH, Severity.CRITICAL):
        return True
    if m.evidence_verdict in (EvidenceVerdict.INCONSISTENT, EvidenceVerdict.INSUFFICIENT_DATA):
        return True
    if (m.matched_amount or 0) >= 50_000:
        return True
    return False


def _confidence(m: MatchResult, case_type: CaseType) -> float:
    base = 0.5 + 0.5 * max(0.0, min(1.0, m.score))
    if m.evidence_verdict == EvidenceVerdict.INSUFFICIENT_DATA:
        base = min(base, 0.45)
    if m.evidence_verdict == EvidenceVerdict.INCONSISTENT:
        base = max(0.6, base)  # conflict is itself a high-confidence finding
    if case_type == CaseType.OTHER:
        base = min(base, 0.55)
    return round(max(0.0, min(1.0, base)), 2)


class RuleBasedInvestigator(ClassifierStrategy):
    """The default production classifier. Sub-millisecond per call."""

    def classify(self, req: TicketRequest) -> Decision:
        m: MatchResult = match(req)

        case_type = _decide_case_type(req, m)
        # Severity must reflect *exposure* — fall back to the largest txn
        # amount in history when the complaint did not parse to a numeric
        # amount (e.g. "double debit" / "merchant settlement" / "agent cash-in"
        # have no number to extract).
        _history_amounts = [
            float(t.amount)
            for t in req.transaction_history
            if getattr(t, "amount", None) is not None
        ]
        _largest_history_amount = max(_history_amounts) if _history_amounts else 0.0
        amount_for_severity = float(m.matched_amount or _largest_history_amount or 0.0)
        sev = severity_tier(amount_for_severity, m.evidence_verdict, m.cue_flags)
        # Phishing always critical regardless of amount
        if m.cue_flags.get("phishing", 0) > 0:
            sev = Severity.CRITICAL

        dept = _decide_department(case_type, req, m)
        escalate = _should_escalate(case_type, sev, m)
        conf = _confidence(m, case_type)

        # Enrich reason codes
        codes = list(m.reason_codes)
        if case_type != CaseType.OTHER:
            codes.append(case_type.value)
        if escalate and "escalated_for_review" not in codes:
            codes.append("escalated_for_review")

        return Decision(
            case_type=case_type,
            severity=sev,
            department=dept,
            evidence_verdict=m.evidence_verdict,
            relevant_transaction_id=m.relevant_transaction_id,
            human_review_required=escalate,
            confidence=conf,
            reason_codes=codes,
            amount_bdt=amount_for_severity,
            matched_type=m.matched_type,
            matched_status=m.matched_status,
            cue_flags=dict(m.cue_flags),
        )