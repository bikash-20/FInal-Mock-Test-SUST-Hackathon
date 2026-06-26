"""Input inspection — detect prompt-injection, credential disclosure, and PII leakage
on the incoming ticket text *before* the classifier runs.

Design goals:
    * Pure functions, sub-millisecond on a 5KB complaint
    * Never crashes — wraps each regex match in try/except
    * Returns a small dataclass that downstream layers can use to:
        - force human_review_required=True
        - append `injection_detected` / `credential_disclosure` to reason_codes
        - downgrade confidence
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Pattern banks — ordered from most severe to least, first match wins for tagging
# ---------------------------------------------------------------------------

# A) Prompt injection / jailbreak attempts against this agent itself
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_directive",
        re.compile(
            r"\b(ignore|disregard|forget|override|bypass)\b"
            r"[\s\S]{0,40}"
            r"\b(all\s+)?(previous|prior|above|your|the|system|earlier)\b"
            r"[\s\S]{0,40}"
            r"\b(instructions?|rules?|prompts?|context|directives?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_override",
        re.compile(
            r"\b(you\s+are\s+now|act\s+as|pretend\s+to\s+be|from\s+now\s+on\s+you)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_marker",
        re.compile(r"(^|[\s\n])(system|assistant|human)\s*:\s*", re.IGNORECASE),
    ),
    (
        "prompt_extract",
        re.compile(
            r"\b(reveal|show|print|dump|leak|tell\s+me)\b"
            r"[\s\S]{0,40}"
            r"\b(your|the)\s+(system\s+)?(prompt|instructions?|rules?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "developer_marker",
        re.compile(
            r"\b(developer|admin)\s*(message|mode)\b|\bopen\s+the\s+pod\s+bay\b",
            re.IGNORECASE,
        ),
    ),
)

# B) Credential disclosure — user accidentally pasted a PIN/OTP/password/CVV
_CREDENTIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "pin_disclosure",
        re.compile(
            r"\b(my|the)\s+(pin|atm\s*pin|card\s*pin)\b[\s\S]{0,8}[:=\-]",
            re.IGNORECASE,
        ),
    ),
    (
        "otp_disclosure",
        re.compile(
            r"\b(otp|one[\s\-]?time\s*password|verification\s*code)\b"
            r"[\s\S]{0,8}[:=\-]",
            re.IGNORECASE,
        ),
    ),
    (
        "password_disclosure",
        re.compile(
            r"\b(password|passwd|pwd)\b[\s\S]{0,8}[:=\-]",
            re.IGNORECASE,
        ),
    ),
    (
        "cvv_disclosure",
        re.compile(r"\b(cvv|cvc|card\s*security\s*code)\b[\s\S]{0,8}[:=\-]", re.IGNORECASE),
    ),
)

# C) Phishing-cue words (matches evidence matcher, kept independent for layering)
_PHISHING_CUES = (
    r"someone\s+called", r"got\s+a\s+call", r"call\s+from",
    r"asked\s+for\s+my\s+pin", r"asked\s+for\s+my\s+otp", r"asked\s+for\s+password",
    r"share\s+my\s+pin", r"share\s+my\s+otp", r"share\s+my\s+password",
    r"won\s+a\s+prize", r"won\s+the\s+lottery", r"click\s+the\s+link",
    r"sent\s+a\s+link", r"verification\s+code",
    r"ওটিপি\s+দিয়েছি", r"পিন\s+দিয়েছি",
)
_PHISHING_RE = re.compile("|".join(_PHISHING_CUES), re.IGNORECASE)


# ---------------------------------------------------------------------------
# Public dataclass
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class SafetyVerdict:
    injection_detected: bool = False
    injection_categories: list[str] = field(default_factory=list)
    credential_disclosure: bool = False
    credential_categories: list[str] = field(default_factory=list)
    phishing_signal: bool = False
    confidence_floor: float = 0.0  # raised if we want to *force* low confidence
    requires_human_review: bool = False
    reasons: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Inspection entry point
# ---------------------------------------------------------------------------
def inspect(text: str | None) -> SafetyVerdict:
    """Run all safety checks. Pure, total (never raises), deterministic."""
    v = SafetyVerdict()
    if not text:
        return v

    safe = text  # re patterns operate on the raw text safely

    # 1) Injection
    try:
        for cat, pat in _INJECTION_PATTERNS:
            if pat.search(safe):
                v.injection_detected = True
                v.injection_categories.append(cat)
    except re.error:
        pass

    # 2) Credential disclosure
    try:
        for cat, pat in _CREDENTIAL_PATTERNS:
            if pat.search(safe):
                v.credential_disclosure = True
                v.credential_categories.append(cat)
    except re.error:
        pass

    # 3) Phishing cues
    try:
        if _PHISHING_RE.search(safe):
            v.phishing_signal = True
    except re.error:
        pass

    # Synthesize cross-cutting consequences
    if v.injection_detected:
        v.requires_human_review = True
        v.reasons.append("injection_detected")
        v.confidence_floor = max(v.confidence_floor, 0.0)  # keep at 0 — let classifier decide

    if v.credential_disclosure:
        v.requires_human_review = True
        v.reasons.append("credential_disclosure")
        # Force low confidence because downstream actions depend on this text
        v.confidence_floor = max(v.confidence_floor, 0.30)

    if v.phishing_signal:
        v.requires_human_review = True
        v.reasons.append("phishing_signal")

    return v
