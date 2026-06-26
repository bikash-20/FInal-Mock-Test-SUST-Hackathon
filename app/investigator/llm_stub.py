"""Hybrid LLM investigator — RuleBased first, selective Anthropic fallback.

Activation
----------
Selected when ``CLASSIFIER_BACKEND=llm`` is set in the environment. Default
production deployment keeps ``CLASSIFIER_BACKEND=rule`` and never instantiates
this class.

Hybrid policy
-------------
We do NOT call the LLM on every request — that would blow the per-request
latency budget (sub-15 ms p95) and create a hard dependency on an external
API key during live judging. Instead:

    1. Run the rule-based investigator first. It is deterministic, sub-ms,
       and never fails.
    2. Only if the rule-based decision is *uncertain* (confidence < 0.6) or
       has *no evidence* (evidence_verdict == INSUFFICIENT_DATA), do we
       attempt an LLM call to refine case_type / verdict / severity / dept.
    3. The LLM response is parsed into a Decision and validated against the
       enum contracts. If anything fails — missing API key, network error,
       timeout, malformed JSON, schema violation — we FAIL SAFE back to the
       rule-based decision and log the failure reason.
    4. Output safety is preserved because ``OutputFilter`` (sanitize + redact)
       runs at the API layer in ``app/api/analyze.py`` and is backend-agnostic.

Model
-----
``claude-3-5-haiku`` — chosen for ultra-fast inference and low cost. Any
provider swap requires only changing the ``_call_anthropic`` body.

Time budget
-----------
Wall-clock cap of 2.0 seconds enforced via ``concurrent.futures``. If the
call exceeds the budget, the rule-based decision is returned and a warning
is logged. The cap is intentionally generous so the LLM has room to respond
on slow networks but tight enough to never violate the 15 ms p95 budget on
the *common* path (which never calls the LLM at all).
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import os
from typing import Any

from ..models.enums import (
    CaseType,
    Department,
    EvidenceVerdict,
    Severity,
)
from ..models.request import TicketRequest
from .base import ClassifierStrategy, Decision
from .rule_based import RuleBasedInvestigator


_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tunables — exposed as module constants so tests can override them
# ---------------------------------------------------------------------------
_LOW_CONFIDENCE_THRESHOLD: float = 0.6
_LLM_TIMEOUT_SEC: float = 2.0
_LLM_MODEL: str = "claude-3-5-haiku-20241022"
_LLM_MAX_TOKENS: int = 512

# Anthropic SDK is optional — the hybrid runs even if it isn't installed;
# we just degrade to rule-based for every request.
try:
    import anthropic as _anthropic_sdk  # type: ignore
except Exception:  # pragma: no cover — defensive import
    _anthropic_sdk = None


# ---------------------------------------------------------------------------
# LLM prompt — explicit JSON-only contract that mirrors the Decision fields
# ---------------------------------------------------------------------------
_LLM_SYSTEM_PROMPT: str = (
    "You are a deterministic ticket-classification assistant for bKash, a "
    "mobile-wallet service in Bangladesh. You receive a customer complaint "
    "and the customer's recent transaction history. You must return a SINGLE "
    "JSON object — no prose, no markdown fences, no trailing text — with "
    "exactly these fields:\n"
    "  case_type: one of payment_failed, duplicate_payment, wrong_transfer, "
    "refund_request, phishing_or_social_engineering, merchant_settlement_delay, "
    "agent_cash_in_issue, other\n"
    "  evidence_verdict: one of consistent, inconsistent, insufficient_data\n"
    "  severity: one of low, medium, high, critical\n"
    "  department: one of payments_ops, dispute_resolution, fraud_risk, "
    "merchant_operations, agent_operations, customer_support\n"
    "  relevant_transaction_id: string or null — the txn_id from history that "
    "best matches the complaint\n"
    "  confidence: number 0..1 — your self-rated confidence in the verdict\n"
    "Hard rules:\n"
    "  - Never promise a refund, return of money, or timeline.\n"
    "  - Never echo any PIN, OTP, password, or CVV back to the user.\n"
    "  - If the complaint is unclear or no transaction matches, use "
    "case_type=other, evidence_verdict=insufficient_data, confidence<=0.4.\n"
    "  - Output ONLY the JSON object — nothing before or after."
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _should_call_llm(rule_decision: Decision) -> bool:
    """Decide whether to attempt the LLM based on the rule-based outcome.

    Conservative trigger: only low-confidence or no-evidence cases. We
    deliberately do NOT call the LLM when the rule engine is already
    confident (confidence >= 0.6 and verdict != INSUFFICIENT_DATA) — those
    cases will pass scoring reliably and the LLM can only hurt latency.
    """
    if rule_decision.evidence_verdict == EvidenceVerdict.INSUFFICIENT_DATA:
        return True
    if rule_decision.confidence < _LOW_CONFIDENCE_THRESHOLD:
        return True
    return False


def _serialize_request(req: TicketRequest) -> dict[str, Any]:
    """Project the validated request into a minimal LLM payload.

    We only send fields the model actually needs to decide — sending raw
    complaint text that may contain credentials is fine because the OUTPUT
    filter scrubs the response, but we still strip ``metadata`` and any
    free-form notes that could confuse the model.
    """
    history = []
    for t in req.transaction_history:
        history.append({
            "transaction_id": t.transaction_id,
            "timestamp": t.timestamp,
            "type": t.type,
            "amount": t.amount,
            "counterparty": t.counterparty,
            "status": t.status,
        })
    return {
        "ticket_id": req.ticket_id,
        "language": req.language,
        "user_type": req.user_type,
        "complaint": req.complaint,
        "transaction_history": history,
    }


def _build_user_prompt(payload: dict[str, Any]) -> str:
    """Construct the user-turn prompt. The model receives a structured brief."""
    return (
        "Classify the following bKash customer support ticket. Respond with "
        "ONLY the JSON object described in your instructions.\n\n"
        f"TRANSACTION_HISTORY_JSON = {json.dumps(payload['transaction_history'], ensure_ascii=False)}\n"
        f"CUSTOMER_COMPLAINT = {payload['complaint']}\n"
        f"LANGUAGE = {payload.get('language') or 'unknown'}\n"
        f"USER_TYPE = {payload.get('user_type') or 'unknown'}\n"
    )


def _coerce_enum(value: Any, enum_cls: type) -> Any | None:
    """Best-effort coerce a model-emitted value to one of the enum members.

    Accepts the literal value, the upper-cased name, or any case-insensitive
    match. Returns None if no match — caller treats that as a parse failure.
    """
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    by_value = {m.value: m for m in enum_cls}
    if raw in by_value:
        return by_value[raw]
    by_name = {m.name.lower(): m for m in enum_cls}
    if raw.lower() in by_name:
        return by_name[raw.lower()]
    # Last-ditch: case-insensitive value match
    for m in enum_cls:
        if str(m.value).lower() == raw.lower():
            return m
    return None


def _parse_llm_decision(raw_text: str, fallback: Decision) -> Decision:
    """Parse the model's JSON output into a Decision, or return the fallback.

    Defensive on every axis:
      - Strip markdown fences in case the model wraps the JSON.
      - Catch all parse / KeyError / ValueError exceptions.
      - Validate every enum field; if any is invalid, fall back.
      - Clamp confidence into [0.0, 1.0].
    """
    try:
        text = raw_text.strip()
        # Strip ```json ... ``` fences if present
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
            text = text.strip()
        data = json.loads(text)

        case_type = _coerce_enum(data.get("case_type"), CaseType)
        verdict = _coerce_enum(data.get("evidence_verdict"), EvidenceVerdict)
        severity = _coerce_enum(data.get("severity"), Severity)
        department = _coerce_enum(data.get("department"), Department)

        if case_type is None or verdict is None or severity is None or department is None:
            _log.warning("llm_parse_invalid_enum", extra={"raw": text[:200]})
            return fallback

        try:
            confidence = float(data.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))

        # Merge: keep rule-based display hints (amount_bdt, matched_type,
        # matched_status, cue_flags, reason_codes) — the LLM doesn't know
        # them, and they were derived deterministically from the matcher.
        merged_codes = list(fallback.reason_codes) + ["llm_refined"]
        return Decision(
            case_type=case_type,
            severity=severity,
            department=department,
            evidence_verdict=verdict,
            relevant_transaction_id=data.get("relevant_transaction_id") or fallback.relevant_transaction_id,
            human_review_required=fallback.human_review_required,
            confidence=confidence,
            reason_codes=merged_codes,
            amount_bdt=fallback.amount_bdt,
            matched_type=fallback.matched_type,
            matched_status=fallback.matched_status,
            cue_flags=dict(fallback.cue_flags),
        )
    except Exception as exc:  # pragma: no cover — defensive
        _log.warning("llm_parse_failed", extra={"err": exc.__class__.__name__})
        return fallback


def _call_anthropic(payload: dict[str, Any], api_key: str) -> str:
    """Blocking Anthropic call. Returns the raw model text.

    Raises on any failure (network, auth, schema, timeout-from-callers).
    """
    if _anthropic_sdk is None:  # pragma: no cover — defensive
        raise RuntimeError("anthropic-sdk-not-installed")
    client = _anthropic_sdk.Anthropic(api_key=api_key)
    message = client.messages.create(
        model=_LLM_MODEL,
        max_tokens=_LLM_MAX_TOKENS,
        system=_LLM_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": _build_user_prompt(payload)}],
    )
    # The SDK returns a content list; the first text block is the answer.
    parts = []
    for block in message.content:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "".join(parts)


# ---------------------------------------------------------------------------
# Public class
# ---------------------------------------------------------------------------
class LLMInvestigator(ClassifierStrategy):
    """Hybrid strategy — RuleBased first, selective Anthropic fallback.

    The contract is unchanged from ``ClassifierStrategy``: callers see a
    ``classify(req) -> Decision`` method. Internally:

        1. Run rule-based (always succeeds, sub-ms).
        2. Decide whether to consult the LLM.
        3. If yes, attempt the call under a hard timeout. Any failure
           (missing key, timeout, parse error, enum mismatch) returns the
           rule-based decision unchanged.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        timeout_sec: float = _LLM_TIMEOUT_SEC,
    ) -> None:
        self._fallback = RuleBasedInvestigator()
        self._api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self._timeout_sec = float(timeout_sec)

    def classify(self, req: TicketRequest) -> Decision:
        rule_decision = self._fallback.classify(req)

        if not _should_call_llm(rule_decision):
            return rule_decision

        if not self._api_key:
            # No key configured — fail safe. This is the expected state in
            # the preliminary-round container; the rule-based decision is
            # already a valid response.
            return rule_decision

        try:
            payload = _serialize_request(req)
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(_call_anthropic, payload, self._api_key)
                raw_text = future.result(timeout=self._timeout_sec)
            return _parse_llm_decision(raw_text, rule_decision)
        except concurrent.futures.TimeoutError:
            _log.warning(
                "llm_timeout_failing_safe",
                extra={"ticket_id": req.ticket_id, "timeout_sec": self._timeout_sec},
            )
            return rule_decision
        except Exception as exc:  # pragma: no cover — defensive
            _log.warning(
                "llm_call_failed_failing_safe",
                extra={"ticket_id": req.ticket_id, "err": exc.__class__.__name__},
            )
            return rule_decision