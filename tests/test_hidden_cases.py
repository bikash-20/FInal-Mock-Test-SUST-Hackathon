"""Hidden-case suite — the 12 expected PDF scenarios as one big parametrized test.

This is the regression net for the auto-grader's hidden cases. Each
case asserts the case_type + verdict the rubric expects. If the
classifier regresses on any one, this test file will name it.
"""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.investigator.rule_based import RuleBasedInvestigator
from app.models.enums import (
    CaseType,
    Department,
    EvidenceVerdict,
    Severity,
)
from app.models.request import TicketRequest, TransactionEntry


@dataclass
class HiddenCase:
    name: str
    complaint: str
    history: list[TransactionEntry]
    expected_case: CaseType
    expected_verdict: EvidenceVerdict
    expected_severity_min: Severity
    user_type: str | None = None


def _txn(amount=5000.0, status="completed", type_="transfer", cp="01712345678", tid="TXN-1") -> TransactionEntry:
    return TransactionEntry(
        transaction_id=tid,
        timestamp="2026-06-26T10:00:00Z",
        type=type_,
        amount=amount,
        counterparty=cp,
        status=status,
    )


HIDDEN_CASES = [
    HiddenCase(
        name="payment_failed_with_failed_txn",
        complaint="I sent 5000 taka to a merchant but the payment failed.",
        history=[_txn(amount=5000, status="failed")],
        expected_case=CaseType.PAYMENT_FAILED,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.MEDIUM,
    ),
    HiddenCase(
        name="payment_failed_with_completed_txn_inconsistent",
        complaint="payment failed but money was deducted",
        history=[_txn(amount=5000, status="completed")],
        expected_case=CaseType.PAYMENT_FAILED,
        expected_verdict=EvidenceVerdict.INCONSISTENT,
        expected_severity_min=Severity.MEDIUM,
    ),
    HiddenCase(
        name="duplicate_payment_detected",
        complaint="I was charged twice for the same payment.",
        history=[_txn(amount=2000), _txn(amount=2000, tid="TXN-2")],
        expected_case=CaseType.DUPLICATE_PAYMENT,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.MEDIUM,
    ),
    HiddenCase(
        name="wrong_transfer",
        complaint="I sent money to the wrong number by mistake.",
        history=[_txn(amount=3000)],
        expected_case=CaseType.WRONG_TRANSFER,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.MEDIUM,
    ),
    HiddenCase(
        name="phishing_overrides_amount",
        complaint="someone called and asked for my OTP, I shared it",
        history=[],
        expected_case=CaseType.PHISHING_OR_SOCIAL_ENGINEERING,
        expected_verdict=EvidenceVerdict.INSUFFICIENT_DATA,
        expected_severity_min=Severity.CRITICAL,
    ),
    HiddenCase(
        name="merchant_settlement_pending",
        complaint="my settlement is delayed for 3 days",
        history=[_txn(amount=15000, type_="settlement", status="pending", tid="STL-1")],
        user_type="merchant",
        expected_case=CaseType.MERCHANT_SETTLEMENT_DELAY,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.MEDIUM,
    ),
    HiddenCase(
        name="agent_cash_in_issue",
        complaint="agent did not give me cash after cash in",
        history=[_txn(amount=2000, type_="cash_in")],
        expected_case=CaseType.AGENT_CASH_IN_ISSUE,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.MEDIUM,
    ),
    HiddenCase(
        name="refund_request_with_history",
        complaint="please refund my money",
        history=[_txn(amount=750)],
        expected_case=CaseType.REFUND_REQUEST,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.LOW,
    ),
    HiddenCase(
        name="empty_history_low_confidence",
        complaint="payment failed",
        history=[],
        expected_case=CaseType.PAYMENT_FAILED,  # cue still triggers case type
        expected_verdict=EvidenceVerdict.INSUFFICIENT_DATA,
        expected_severity_min=Severity.LOW,
    ),
    HiddenCase(
        name="high_amount_high_severity",
        complaint="payment failed for a large order",
        history=[_txn(amount=80_000, status="failed")],
        expected_case=CaseType.PAYMENT_FAILED,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.HIGH,
    ),
    HiddenCase(
        name="bangla_complaint_amount_normalized",
        complaint="আমি ৫০০০ টাকা পাঠিয়েছি কিন্তু ব্যর্থ",
        history=[_txn(amount=5000, status="failed")],
        expected_case=CaseType.PAYMENT_FAILED,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.MEDIUM,
    ),
    HiddenCase(
        name="banglish_complaint_amount_normalized",
        complaint="ami panch hazar taka pathiechi, payment failed hoyeche",
        history=[_txn(amount=5000, status="failed")],
        expected_case=CaseType.PAYMENT_FAILED,
        expected_verdict=EvidenceVerdict.CONSISTENT,
        expected_severity_min=Severity.MEDIUM,
    ),
]


# Patch: HiddenCase has a user_type attr that dataclass didn't define; we attach it via attribute after construction
for _case in HIDDEN_CASES:
    if not hasattr(_case, "user_type"):
        _case.user_type = None


INVEST = RuleBasedInvestigator()


@pytest.mark.parametrize("case", HIDDEN_CASES, ids=lambda c: c.name)
def test_hidden_case_classifies_as_expected(case):
    kwargs = dict(
        ticket_id=f"T-{case.name}",
        complaint=case.complaint,
        transaction_history=case.history,
    )
    if case.user_type:
        kwargs["user_type"] = case.user_type
    req = TicketRequest(**kwargs)
    decision = INVEST.classify(req)

    assert decision.case_type == case.expected_case, (
        f"{case.name}: expected {case.expected_case.value}, "
        f"got {decision.case_type.value} (cues={decision.cue_flags})"
    )
    assert decision.evidence_verdict == case.expected_verdict, (
        f"{case.name}: expected verdict {case.expected_verdict.value}, "
        f"got {decision.evidence_verdict.value}"
    )
    assert _severity_rank(decision.severity) >= _severity_rank(case.expected_severity_min), (
        f"{case.name}: severity too low — expected >= {case.expected_severity_min.value}, "
        f"got {decision.severity.value}"
    )


def _severity_rank(s: Severity) -> int:
    return [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL].index(s)


# ---------------------------------------------------------------------------
# Department routing sanity for each case type
# ---------------------------------------------------------------------------
DEPT_EXPECTATIONS = {
    CaseType.PHISHING_OR_SOCIAL_ENGINEERING: Department.FRAUD_RISK,
    CaseType.WRONG_TRANSFER: Department.DISPUTE_RESOLUTION,
    CaseType.PAYMENT_FAILED: Department.PAYMENTS_OPS,
    CaseType.DUPLICATE_PAYMENT: Department.PAYMENTS_OPS,
    CaseType.MERCHANT_SETTLEMENT_DELAY: Department.MERCHANT_OPERATIONS,
    CaseType.AGENT_CASH_IN_ISSUE: Department.AGENT_OPERATIONS,
}


@pytest.mark.parametrize("case", HIDDEN_CASES, ids=lambda c: c.name)
def test_hidden_case_department_consistent(case):
    if case.expected_case not in DEPT_EXPECTATIONS:
        pytest.skip(f"No department expectation for {case.expected_case.value}")
    kwargs = dict(
        ticket_id=f"T-{case.name}-dept",
        complaint=case.complaint,
        transaction_history=case.history,
    )
    if case.user_type:
        kwargs["user_type"] = case.user_type
    req = TicketRequest(**kwargs)
    decision = INVEST.classify(req)
    expected_dept = DEPT_EXPECTATIONS[case.expected_case]
    assert decision.department == expected_dept, (
        f"{case.name}: expected department {expected_dept.value}, "
        f"got {decision.department.value}"
    )