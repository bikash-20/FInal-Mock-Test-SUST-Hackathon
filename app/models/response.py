"""Response schema — PDF §6, §6.1.

Strict Pydantic v2 model with no extra fields allowed (extra='forbid'
on the route side via response_model_exclude_none=False). The auto-grader
performs field-name and enum-value exact-match scoring.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .enums import CaseType, Department, EvidenceVerdict, Severity


class AnalyzeResponse(BaseModel):
    """Final response body returned to the harness (PDF §6)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    ticket_id: str = Field(..., min_length=1)
    relevant_transaction_id: str | None = Field(default=None)
    evidence_verdict: EvidenceVerdict
    case_type: CaseType
    severity: Severity
    department: Department
    agent_summary: str = Field(..., min_length=1)
    recommended_next_action: str = Field(..., min_length=1)
    customer_reply: str = Field(..., min_length=1)
    human_review_required: bool
    confidence: float = Field(..., ge=0.0, le=1.0)
    reason_codes: list[str] = Field(default_factory=list)