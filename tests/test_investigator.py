"""Investigator tests — verify the rule-based classifier picks the right
case_type / department / severity for the canonical hidden-case suite."""
from __future__ import annotations

import pytest

from app.investigator.rule_based import RuleBasedInvestigator
from app.models.enums import (
    CaseType,
    Department,
    EvidenceVerdict,
    Severity,
)
from app.models.request import TicketRequest, TransactionEntry


INVEST = RuleBasedInvestigator()


def _hist(amount: float = 5000.0, status: str = "completed", type_: str = "transfer") -> list[TransactionEntry]:
    return [
        TransactionEntry(
            transaction_id="TXN-1",
            timestamp="2026-06-26T10:00:00Z",
            type=type_,
            amount=amount,
            counterparty="01712345678",
            status=status,
        )
    ]


def test_payment_failed_when_status_failed():
    req = TicketRequest(
        ticket_id="T-1",
        complaint="I sent money but it failed and I didn't receive.",
        transaction_history=_hist(status="failed"),
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.PAYMENT_FAILED
    assert d.department == Department.PAYMENTS_OPS


def test_payment_failed_inconsistent_when_status_completed_but_user_says_failed():
    req = TicketRequest(
        ticket_id="T-2",
        complaint="payment failed but money deducted",
        transaction_history=_hist(status="completed"),
    )
    d = INVEST.classify(req)
    assert d.evidence_verdict == EvidenceVerdict.INCONSISTENT
    assert d.human_review_required is True


def test_duplicate_payment_detected():
    req = TicketRequest(
        ticket_id="T-3",
        complaint="I was charged twice for the same order",
        transaction_history=_hist(amount=2000),
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.DUPLICATE_PAYMENT


def test_wrong_transfer_routes_to_dispute_resolution():
    req = TicketRequest(
        ticket_id="T-4",
        complaint="sent to wrong number by mistake",
        transaction_history=_hist(),
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.WRONG_TRANSFER
    assert d.department == Department.DISPUTE_RESOLUTION


def test_refund_request_low_value_routes_to_customer_support():
    req = TicketRequest(
        ticket_id="T-5",
        complaint="please refund my money",
        transaction_history=_hist(amount=300),
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.REFUND_REQUEST
    assert d.department == Department.CUSTOMER_SUPPORT


def test_refund_request_high_value_routes_to_dispute_resolution():
    req = TicketRequest(
        ticket_id="T-6",
        complaint="please refund my money",
        transaction_history=_hist(amount=10_000),
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.REFUND_REQUEST
    assert d.department == Department.DISPUTE_RESOLUTION


def test_phishing_overrides_everything():
    req = TicketRequest(
        ticket_id="T-7",
        complaint="someone called and asked for my OTP, I shared my otp: 1234",
        transaction_history=[],
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.PHISHING_OR_SOCIAL_ENGINEERING
    assert d.severity == Severity.CRITICAL
    assert d.department == Department.FRAUD_RISK
    assert d.human_review_required is True


def test_merchant_settlement_delay_from_user_type():
    req = TicketRequest(
        ticket_id="T-8",
        complaint="settlement is pending for my store",
        user_type="merchant",
        transaction_history=_hist(type_="settlement", status="pending"),
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.MERCHANT_SETTLEMENT_DELAY
    assert d.department == Department.MERCHANT_OPERATIONS


def test_agent_cash_in_issue_routes_correctly():
    req = TicketRequest(
        ticket_id="T-9",
        complaint="agent didn't give me cash after deposit",
        transaction_history=_hist(type_="cash_in", status="completed"),
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.AGENT_CASH_IN_ISSUE
    assert d.department == Department.AGENT_OPERATIONS


def test_other_when_nothing_matches():
    req = TicketRequest(
        ticket_id="T-10",
        complaint="just wanted to say hi",
        transaction_history=[],
    )
    d = INVEST.classify(req)
    assert d.case_type == CaseType.OTHER
    assert d.severity == Severity.LOW
    assert d.human_review_required is True  # verdict is insufficient


def test_empty_history_forces_insufficient_verdict():
    req = TicketRequest(
        ticket_id="T-11",
        complaint="payment failed",
        transaction_history=[],
    )
    d = INVEST.classify(req)
    assert d.evidence_verdict == EvidenceVerdict.INSUFFICIENT_DATA
    assert d.relevant_transaction_id is None


def test_high_amount_triggers_human_review():
    req = TicketRequest(
        ticket_id="T-12",
        complaint="payment failed",
        transaction_history=_hist(amount=75_000, status="failed"),
    )
    d = INVEST.classify(req)
    assert d.severity in (Severity.HIGH, Severity.CRITICAL)
    assert d.human_review_required is True


def test_confidence_is_bounded():
    req = TicketRequest(
        ticket_id="T-13",
        complaint="please refund",
        transaction_history=_hist(amount=500),
    )
    d = INVEST.classify(req)
    assert 0.0 <= d.confidence <= 1.0


def test_reason_codes_are_snake_case():
    req = TicketRequest(
        ticket_id="T-14",
        complaint="payment failed twice",
        transaction_history=_hist(status="failed"),
    )
    d = INVEST.classify(req)
    for code in d.reason_codes:
        assert code == code.lower()
        assert " " not in code