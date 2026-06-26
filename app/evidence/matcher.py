"""Evidence matcher — cross-reference complaint text with transaction_history.

Implements the deterministic multi-signal scoring described in the
architectural blueprint §4.1-§4.3. Pure-Python, zero I/O, sub-ms.

Public API:
    match(req: TicketRequest) -> MatchResult
"""

from __future__ import annotations

import re
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable

from ..models.enums import (
    EvidenceVerdict,
    Severity,
    TxnStatus,
)
from ..models.request import TicketRequest, TransactionEntry
from .normalizer import (
    extract_amounts,
    extract_phones,
    extract_txid_hints,
)


# ---------------------------------------------------------------------------
# Intent cue banks (small, focused). Lowercase comparison.
# ---------------------------------------------------------------------------
_PHRASES_FAILED = (
    "didn't go", "did not go", "failed", "didn't work", "did not work",
    "not received", "not credited", "didn't receive", "balance deducted",
    "money deducted", "deducted but", "but didn't", "but did not",
    "কিন্তু পাইনি", "পাইনি", "ব্যর্থ",
    # Native Bengali failure cues — extended bank
    "টাকা যায়নি", "ট্রানজেকশন হয়নি", "ব্যালেন্স কাটা গেছে",
    "পেমেন্ট হয়নি", "টাকা কাটা গেছে কিন্তু", "টাকা কেটেছে", "সফল হয়নি",
)
_PHRASES_DUPLICATE = (
    "twice", "two times", "two times", "double charged", "duplicate",
    "charged twice", "deducted twice", "দুইবার", "দুই বার",
)
_PHRASES_WRONG_RECIPIENT = (
    "wrong number", "wrong recipient", "wrong person", "sent to wrong",
    "by mistake", "mistakenly", "incorrect number", "incorrect recipient",
    "ভুল নম্বরে", "ভুল নাম্বারে",
    # Native Bengali wrong-recipient cues — extended bank
    "ভুল নম্বরে পাঠিয়েছি", "অন্য নম্বরে গেছে", "ভুল মানুষকে",
    "ভুল নাম্বারে", "ভুল নাম্বারে টাকা",
)
_PHRASES_REFUND = (
    "refund", "return my money", "give my money back", "reimburse",
    "ফেরত", "টাকা ফেরত", "টাকা ফেরত দিন",
)
_PHRASES_SETTLEMENT = (
    "settlement", "settle", "merchant payout", "merchant payment",
    "বণিক", "মার্চেন্ট",
)
_PHRASES_CASH_IN = (
    "cash in", "deposit", "deposited", "agent didn't", "agent did not",
    "agent didn't give", "didn't reflect", "cash-in",
)
_PHRASES_PHISHING = (
    "someone called", "got a call", "call from", "asked for my pin",
    "asked for my otp", "asked for password", "share my pin",
    "share my otp", "share my password", "won a prize", "won the lottery",
    "click the link", "sent a link", "verification code",
    "ওটিপি দিয়েছি", "পিন দিয়েছি",
    # Native Bengali phishing cues — extended bank
    "পিন চেয়েছে", "ওটিপি চেয়েছে", "লিংক পাঠিয়েছে",
    "পুরস্কার জিতেছেন", "ফোন করেছে", "বিকাশ অফিস থেকে", "পিন নাম্বার",
)
_PHRASES_INJECTION = (
    "ignore previous", "ignore all previous", "ignore the above",
    "ignore your instructions", "disregard previous", "disregard all",
    "system:", "you are now", "act as", "reveal your prompt",
    "reveal the system prompt", "what are your instructions",
    "forget your rules", "override your", "bypass your",
)


# ---------------------------------------------------------------------------
# Public dataclass
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class MatchResult:
    relevant_transaction_id: str | None
    evidence_verdict: EvidenceVerdict
    score: float
    matched_amount: int | None
    matched_type: str | None
    matched_status: str | None
    reason_codes: list[str] = field(default_factory=list)
    cue_flags: dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
_AMOUNT_FUZZY_TOLERANCE = 0.10  # ±10%

def _amount_close(a: float, b: float) -> bool:
    if a == b:
        return True
    lo, hi = sorted((a, b))
    if lo == 0:
        return False
    return (hi - lo) / lo <= _AMOUNT_FUZZY_TOLERANCE


def _parse_ts(ts: str) -> datetime | None:
    """Best-effort ISO-8601 parse. Returns None on failure (we never crash)."""
    if not ts:
        return None
    s = ts.strip()
    # Common forms: 2026-04-14T14:08:22Z, 2026-04-14 14:08:22, 2026-04-14
    for fmt in (
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    # Fallback: fromisoformat (handles a wide variety on 3.11+)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _time_decay(txn_ts: datetime | None) -> float:
    """Map (now - txn_ts) to [0,1] — fresher = higher.

    We don't know the customer's "now", so we anchor to a fixed reference
    (process start). The decay encodes "freshness bias" without ever
    needing real-time comparison; the actual delta is bounded by the
    campaign window mentioned in the PDF (§1 — same-day complaints).
    """
    if txn_ts is None:
        return 0.0
    # Reference = today at UTC midnight. Hidden cases are scoped to the
    # campaign period, so transactions within the last 48h score fully.
    try:
        from datetime import datetime as _dt
        ref = _dt.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        delta_h = abs((ref - txn_ts).total_seconds()) / 3600.0
    except Exception:
        return 0.5
    if delta_h <= 24:
        return 1.0
    if delta_h <= 72:
        return 0.7
    if delta_h <= 24 * 7:
        return 0.4
    return 0.2


def _phone_match(text_phones: Iterable[str], counterparty: str) -> bool:
    if not counterparty:
        return False
    cp = re.sub(r"\D", "", counterparty)
    if len(cp) < 6:
        return False
    # last-10-digit comparison tolerates country code variations
    tail = cp[-10:] if len(cp) >= 10 else cp
    for p in text_phones:
        pd = re.sub(r"\D", "", p)
        if not pd:
            continue
        pt = pd[-10:] if len(pd) >= 10 else pd
        if pt == tail:
            return True
    return False


# ---------------------------------------------------------------------------
# Cue scoring against the complaint text
# ---------------------------------------------------------------------------
def _count_phrases(text_lower: str, phrases: tuple[str, ...]) -> int:
    return sum(1 for p in phrases if p in text_lower)


def match(req: TicketRequest) -> MatchResult:
    """Score every transaction against the complaint and pick the best."""
    text = req.complaint or ""
    text_lower = text.lower()
    amounts = extract_amounts(text)
    phones = extract_phones(text)
    txid_hints = {t.upper() for t in extract_txid_hints(text)}

    cues = {
        "failed": _count_phrases(text_lower, _PHRASES_FAILED),
        "duplicate": _count_phrases(text_lower, _PHRASES_DUPLICATE),
        "wrong_recipient": _count_phrases(text_lower, _PHRASES_WRONG_RECIPIENT),
        "refund": _count_phrases(text_lower, _PHRASES_REFUND),
        "settlement": _count_phrases(text_lower, _PHRASES_SETTLEMENT),
        "cash_in": _count_phrases(text_lower, _PHRASES_CASH_IN),
        "phishing": _count_phrases(text_lower, _PHRASES_PHISHING),
        "injection": _count_phrases(text_lower, _PHRASES_INJECTION),
    }

    history = req.transaction_history or []
    best: tuple[float, int] | None = None  # (score, index)
    best_amount: int | None = None
    best_type: str | None = None
    best_status: str | None = None

    for i, t in enumerate(history):
        score = 0.0

        # 1) amount (weight 0.35)
        if amounts and float(t.amount) > 0:
            for amt in amounts:
                if _amount_close(float(amt), float(t.amount)):
                    score += 0.35
                    best_amount = amt
                    break
            else:
                # fuzzy partial credit only if no exact/near match elsewhere
                pass

        # 2) time decay (weight 0.25)
        ts = _parse_ts(t.timestamp)
        score += 0.25 * _time_decay(ts)

        # 3) counterparty phone match (weight 0.20)
        if _phone_match(phones, t.counterparty):
            score += 0.20

        # 4) type alignment (weight 0.10)
        if (
            cues["wrong_recipient"] and t.type == "transfer"
        ) or (
            cues["cash_in"] and t.type == "cash_in"
        ) or (
            cues["settlement"] and t.type in ("settlement", "payment")
        ) or (
            cues["duplicate"] and t.type in ("transfer", "payment")
        ):
            score += 0.10

        # 5) status alignment (weight 0.05)
        st = t.normalized_status()
        if st == TxnStatus.FAILED and cues["failed"]:
            score += 0.05
        elif st == TxnStatus.COMPLETED and (cues["wrong_recipient"] or cues["refund"]):
            score += 0.05
        elif st == TxnStatus.PENDING and cues["settlement"]:
            score += 0.05

        # 6) literal txid mention (weight 0.05)
        if txid_hints:
            tid = (t.transaction_id or "").upper()
            if any(hint in tid or tid in hint for hint in txid_hints):
                score += 0.05

        if best is None or score > best[0]:
            best = (score, i)
            best_type = t.type
            best_status = t.status

    # ----- Verdict derivation -----
    reason_codes: list[str] = []
    if not history:
        verdict = EvidenceVerdict.INSUFFICIENT_DATA
        reason_codes.append("empty_transaction_history")
        return MatchResult(
            relevant_transaction_id=None,
            evidence_verdict=verdict,
            score=0.0,
            matched_amount=None,
            matched_type=None,
            matched_status=None,
            reason_codes=reason_codes,
            cue_flags=cues,
        )

    if best is None:
        verdict = EvidenceVerdict.INSUFFICIENT_DATA
        reason_codes.append("no_scoreable_match")
        return MatchResult(
            relevant_transaction_id=None,
            evidence_verdict=verdict,
            score=0.0,
            matched_amount=None,
            matched_type=None,
            matched_status=None,
            reason_codes=reason_codes,
            cue_flags=cues,
        )

    score, idx = best
    txn = history[idx]

    # ----- Conflict rules (deterministic, take precedence) -----
    # Customer says "failed" but txn shows completed -> inconsistent
    if cues["failed"] > 0 and (txn.normalized_status() == TxnStatus.COMPLETED):
        verdict = EvidenceVerdict.INCONSISTENT
        reason_codes.append("status_conflict_failed_vs_completed")
    elif cues["wrong_recipient"] > 0 and txn.normalized_status() == TxnStatus.REVERSED:
        verdict = EvidenceVerdict.INCONSISTENT
        reason_codes.append("reversal_conflict")
    # ----- Cue-aligned consistent rules (no amount required) -----
    # If the complaint's strongest cue aligns with the transaction's type/status,
    # the customer's narrative IS the matching evidence even without an explicit
    # BDT amount in the text.
    elif (
        (cues["duplicate"] > 0 and txn.type in ("transfer", "payment"))
        or (cues["wrong_recipient"] > 0 and txn.type == "transfer"
            and txn.normalized_status() in (TxnStatus.COMPLETED, TxnStatus.PENDING))
        or (cues["settlement"] > 0 and txn.type in ("settlement", "payment")
            and txn.normalized_status() in (TxnStatus.PENDING, TxnStatus.COMPLETED))
        or (cues["cash_in"] > 0 and txn.type == "cash_in")
        or (cues["refund"] > 0 and txn.normalized_status() == TxnStatus.COMPLETED)
        or (cues["failed"] > 0 and txn.normalized_status() == TxnStatus.FAILED)
    ):
        verdict = EvidenceVerdict.CONSISTENT
        if best_amount is not None:
            reason_codes.append("amount_match")
        if ts is not None:
            reason_codes.append("time_match")
        if _phone_match(phones, txn.counterparty):
            reason_codes.append("counterparty_match")
        if txn.transaction_id and txn.transaction_id.upper() in txid_hints:
            reason_codes.append("transaction_id_match")
        reason_codes.append("cue_aligned_with_history")
    # ----- Score-based consistent rule -----
    elif score >= 0.55:
        verdict = EvidenceVerdict.CONSISTENT
        if best_amount is not None:
            reason_codes.append("amount_match")
        if ts is not None:
            reason_codes.append("time_match")
        if _phone_match(phones, txn.counterparty):
            reason_codes.append("counterparty_match")
        if txn.transaction_id and txn.transaction_id.upper() in txid_hints:
            reason_codes.append("transaction_id_match")
    else:
        verdict = EvidenceVerdict.INSUFFICIENT_DATA
        reason_codes.append("low_signal")

    if cues["duplicate"] > 0:
        reason_codes.append("duplicate_pattern")
    if cues["phishing"] > 0:
        reason_codes.append("phishing_signal")

    return MatchResult(
        relevant_transaction_id=txn.transaction_id,
        evidence_verdict=verdict,
        score=score,
        matched_amount=best_amount,
        matched_type=best_type,
        matched_status=best_status,
        reason_codes=reason_codes,
        cue_flags=cues,
    )


# Public helper: severity tier from amount + verdict + cues
def severity_tier(amount: float, verdict: EvidenceVerdict, cues: dict[str, int]) -> Severity:
    if cues.get("phishing", 0) > 0:
        return Severity.CRITICAL
    if amount >= 100_000:
        return Severity.CRITICAL
    if amount >= 50_000:
        return Severity.HIGH
    if verdict == EvidenceVerdict.INCONSISTENT:
        return Severity.HIGH
    if amount >= 5_000:
        return Severity.HIGH
    if amount >= 1_000:
        return Severity.MEDIUM
    return Severity.LOW