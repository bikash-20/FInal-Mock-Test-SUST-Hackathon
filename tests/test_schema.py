"""Schema tests — every PDF-required field is present and typed correctly."""
from __future__ import annotations

from typing import get_args, get_origin

import pytest
from pydantic import ValidationError

from app.models.enums import (
    CaseType,
    Channel,
    Department,
    EvidenceVerdict,
    Language,
    Severity,
    TxnStatus,
    TxnType,
    UserType,
)
from app.models.request import TicketRequest, TransactionEntry
from app.models.response import AnalyzeResponse


# ---------------------------------------------------------------------------
# Enum contract — exact-match strings the auto-grader depends on
# ---------------------------------------------------------------------------
EXPECTED_CASE_TYPES = {
    "wrong_transfer",
    "payment_failed",
    "refund_request",
    "duplicate_payment",
    "merchant_settlement_delay",
    "agent_cash_in_issue",
    "phishing_or_social_engineering",
    "other",
}
EXPECTED_DEPARTMENTS = {
    "customer_support",
    "dispute_resolution",
    "payments_ops",
    "merchant_operations",
    "agent_operations",
    "fraud_risk",
}
EXPECTED_SEVERITY = {"low", "medium", "high", "critical"}
EXPECTED_EVIDENCE = {"consistent", "inconsistent", "insufficient_data"}


def test_case_type_enum_values_match_pdf():
    assert {c.value for c in CaseType} == EXPECTED_CASE_TYPES


def test_department_enum_values_match_pdf():
    assert {c.value for c in Department} == EXPECTED_DEPARTMENTS


def test_severity_enum_values_match_pdf():
    assert {c.value for c in Severity} == EXPECTED_SEVERITY


def test_evidence_verdict_enum_values_match_pdf():
    assert {c.value for c in EvidenceVerdict} == EXPECTED_EVIDENCE


# ---------------------------------------------------------------------------
# Request model — PDF §5 / §5.1 / §5.2
# ---------------------------------------------------------------------------
def test_ticket_request_minimal_required_only():
    req = TicketRequest(ticket_id="T-1", complaint="My money didn't go through.")
    assert req.ticket_id == "T-1"
    assert req.complaint == "My money didn't go through."
    assert req.transaction_history == []
    assert req.metadata == {}
    assert req.language is None
    assert req.channel is None
    assert req.user_type is None


def test_ticket_request_rejects_empty_complaint():
    with pytest.raises(ValidationError):
        TicketRequest(ticket_id="T-2", complaint="")


def test_ticket_request_rejects_empty_ticket_id():
    with pytest.raises(ValidationError):
        TicketRequest(ticket_id="", complaint="hi")


def test_ticket_request_extra_fields_are_ignored():
    req = TicketRequest(
        ticket_id="T-3",
        complaint="payment failed",
        unknown_field="ignored",
        another_unknown=42,
    )
    assert not hasattr(req, "unknown_field")


def test_transaction_entry_minimal_valid():
    e = TransactionEntry(
        transaction_id="TX1",
        timestamp="2026-04-14T12:00:00Z",
        type="transfer",
        amount=1000.0,
        counterparty="01712345678",
        status="completed",
    )
    assert e.normalized_type() == TxnType.TRANSFER
    assert e.normalized_status() == TxnStatus.COMPLETED


def test_transaction_entry_normalizes_unknown_types_safely():
    e = TransactionEntry(
        transaction_id="TX1",
        timestamp="2026-04-14T12:00:00Z",
        type="crypto_swap",
        amount=0.0,
        counterparty="",
        status="weird_state",
    )
    assert e.normalized_type() is None
    assert e.normalized_status() is None


def test_ticket_normalized_user_type_defaults_to_unknown():
    req = TicketRequest(ticket_id="T-4", complaint="hi")
    assert req.normalized_user_type() == UserType.UNKNOWN
    assert req.normalized_language() is None
    assert req.normalized_channel() is None


# ---------------------------------------------------------------------------
# Response model — PDF §6 / §6.1 (extra='forbid')
# ---------------------------------------------------------------------------
def test_response_all_required_fields_present():
    r = AnalyzeResponse(
        ticket_id="T-1",
        evidence_verdict="consistent",
        case_type="payment_failed",
        severity="high",
        department="payments_ops",
        agent_summary="summary",
        recommended_next_action="next",
        customer_reply="reply",
        human_review_required=False,
        confidence=0.8,
    )
    assert r.ticket_id == "T-1"
    assert r.relevant_transaction_id is None
    assert r.reason_codes == []


def test_response_rejects_unknown_field():
    with pytest.raises(ValidationError):
        AnalyzeResponse.model_validate({
            "ticket_id": "T-1",
            "evidence_verdict": "consistent",
            "case_type": "other",
            "severity": "low",
            "department": "customer_support",
            "agent_summary": "summary",
            "recommended_next_action": "next",
            "customer_reply": "reply",
            "human_review_required": False,
            "confidence": 0.5,
            "evil_extra": "should not be accepted",
        })


def test_response_confidence_bounds():
    base = dict(
        ticket_id="T-1",
        evidence_verdict="consistent",
        case_type="other",
        severity="low",
        department="customer_support",
        agent_summary="summary",
        recommended_next_action="next",
        customer_reply="reply",
        human_review_required=False,
    )
    with pytest.raises(ValidationError):
        AnalyzeResponse(**base, confidence=-0.01)
    with pytest.raises(ValidationError):
        AnalyzeResponse(**base, confidence=1.01)


def test_response_relevant_transaction_id_can_be_none():
    r = AnalyzeResponse(
        ticket_id="T-1",
        relevant_transaction_id=None,
        evidence_verdict="insufficient_data",
        case_type="other",
        severity="low",
        department="customer_support",
        agent_summary="summary",
        recommended_next_action="next",
        customer_reply="reply",
        human_review_required=True,
        confidence=0.0,
    )
    assert r.relevant_transaction_id is None
    # JSON serialization must produce null, not the string "None"
    j = r.model_dump_json()
    assert '"relevant_transaction_id":null' in j