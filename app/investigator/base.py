"""Strategy interface and Decision dataclass for the Investigator."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..models.enums import (
    CaseType,
    Department,
    EvidenceVerdict,
    Severity,
)
from ..models.request import TicketRequest


@dataclass(slots=True)
class Decision:
    """Internal intermediate representation produced by a ClassifierStrategy.

    The API layer converts this into the public AnalyzeResponse, with
    safety scrubbing and templated reply construction.
    """
    case_type: CaseType
    severity: Severity
    department: Department
    evidence_verdict: EvidenceVerdict
    relevant_transaction_id: str | None
    human_review_required: bool
    confidence: float
    reason_codes: list[str] = field(default_factory=list)
    # Display hints used by reply builder:
    amount_bdt: float = 0.0
    matched_type: str | None = None
    matched_status: str | None = None
    cue_flags: dict[str, int] = field(default_factory=dict)


class ClassifierStrategy(ABC):
    """Abstract Strategy — PDF §"Architectural Pattern".

    Swap implementations via CLASSIFIER_BACKEND env var.
    """

    @abstractmethod
    def classify(self, req: TicketRequest) -> Decision:
        """Produce a Decision from a validated TicketRequest."""
        raise NotImplementedError


def select_strategy(name: str) -> ClassifierStrategy:
    """Factory — keeps module-level imports light to keep cold start fast."""
    n = (name or "rule").strip().lower()
    if n == "rule":
        # Local import to avoid circulars and to keep `llm` cold path tiny.
        from .rule_based import RuleBasedInvestigator
        return RuleBasedInvestigator()
    if n == "llm":
        from .llm_stub import LLMInvestigator
        return LLMInvestigator()
    raise ValueError(f"Unknown CLASSIFIER_BACKEND: {name!r}")