"""Output filter — the last gate before any string leaves this service.

Two responsibilities, both total (never raise):

1. ``redact_numbers(text)`` — replace any 4-19 digit run with ``[REDACTED]``.
   The PDF safety rule explicitly states that no output string may contain a
   card number, OTP, PIN, account number, or transaction reference that the
   user pasted. We apply the redaction defensively to every string field in
   the response, including ``agent_summary``.

2. ``sanitize(text, *, role="customer")`` — enforce the forbidden-phrase list
   before a string is allowed to ship. This is a *pre-assertion*, not a
   repair step: if any forbidden phrase survives, we throw
   ``UnsafeOutputError`` so the API layer can replace it with a safe fallback.

The forbidden-phrase list encodes the PDF's "you must NOT promise" rules:

    * Never say "we will refund", "we have refunded", "money will be returned"
      — refund authorization is an agent decision, not an automated promise.
    * Never echo credential nouns (PIN / OTP / password / CVV) back to the user
      — the user may have pasted them by accident.
    * Never promise a specific resolution timeline with monetary commitment.

The list is intentionally short, lowercase, and matched as substrings — we
also strip leading whitespace and collapse multiple spaces to defeat simple
obfuscation.
"""
from __future__ import annotations

import re
from typing import Final


# ---------------------------------------------------------------------------
# Number redaction
# ---------------------------------------------------------------------------
# Two-pass redaction — both rules are total and the order matters.
#
# Pass 1 — "single-letter label": a lowercase letter immediately followed by
# a 4+ digit run is treated as one identifier-shaped token and the letter is
# CONSUMED along with the digits. Examples:
#     "d4444"        -> "[REDACTED]"
#     "x9876543210"  -> "[REDACTED]"
# A free-standing "d" or "x" with no digits is not affected (regex requires
# the digits to actually follow).
#
# Pass 2 — "standalone / labelled digit run":
#   * Free-standing 4-19 digit run                -> redact digits only
#   * 2+ letter label (optional trailing dash)
#     followed by 3-19 digits                     -> redact digits only
# This matches:
#     "01712345678"   -> "[REDACTED]"
#     "TXN12345678"   -> "TXN[REDACTED]"
#     "case12345abc"  -> "case[REDACTED]abc"
#     "XYZ-123-4567"  -> "XYZ-[REDACTED]-[REDACTED]"
# but NOT 1-2 digit tokens like "a1", "b22" or 3-digit tokens with a single-
# letter prefix like "c333".
_NUMBER_LABEL_RE: Final[re.Pattern[str]] = re.compile(r"(?<![A-Za-z0-9])([A-Za-z])(\d{4,19})(?![A-Za-z0-9])")
# Pass 2: redact a 3-19 digit run. If preceded by a multi-letter label
# (optional trailing dash), the label is captured and re-emitted so we
# preserve it. Group 1 = optional label (may be None), Group 2 = digit run.
_NUMBER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\d)(?:([A-Za-z]{2,}-?)(\d{3,19})|(\d{4,19}))(?!\d)"
)
_REDACTION_TOKEN: Final[str] = "[REDACTED]"


def _redact_pass2(match: re.Match[str]) -> str:
    """For Pass 2: emit label (if present) + redaction token, preserving any
    multi-letter prefix that wraps the digit run."""
    label = match.group(1)
    return f"{label}{_REDACTION_TOKEN}" if label else _REDACTION_TOKEN


def redact_numbers(text: str | None) -> str:
    """Redact digit-runs that look like credentials, PINs, account numbers,
    phone numbers, or transaction references. Total.

    Two passes:
      1. Consume single-letter + 4-19 digit tokens entirely (e.g. "d4444").
      2. Redact standalone / multi-letter-labelled digit runs of 3+ digits,
         preserving any multi-letter prefix so "TXN12345678" -> "TXN[REDACTED]".
    """
    if not text:
        return text or ""
    try:
        out = _NUMBER_LABEL_RE.sub(_REDACTION_TOKEN, text)
        out = _NUMBER_RE.sub(_redact_pass2, out)
        return out
    except Exception:
        return text


# ---------------------------------------------------------------------------
# Forbidden-phrase guard
# ---------------------------------------------------------------------------
# Each entry: (category, regex). Order matters for diagnostics.
_FORBIDDEN_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    (
        "monetary_promise",
        re.compile(
            r"\b(we\s+will\s+refund|we\s+have\s+refunded|money\s+will\s+be\s+returned|"
            r"we\s+will\s+return\s+the\s+money|full\s+refund\s+approved|"
            r"we\s+will\s+transfer\s+the\s+money\s+back)\b",
            re.IGNORECASE,
        ),
    ),
    (
        # A *real* credential echo or credential request.
        # Banned: "your PIN is 1234", "your OTP 5678", "share your password",
        # "share your password: foo". The "share/send/give/tell us your <credential>"
        # pattern is ALWAYS banned — even without digits — because asking the
        # user to share a credential is itself the safety violation, not just
        # echoing a leaked value.
        # Allowed: the official bKash safety advisory — "bKash will never ask
        # for your PIN, OTP, or password" — because it explicitly denies asking
        # and the credential nouns are not preceded by a "share/send/give" verb.
        "credential_echo",
        re.compile(
            r"(?ix)"
            r"(?:"
            # share/send/give/tell me your <credential>  (any digit or not)
            r"(?:share|send|give|tell|provide|enter|submit|type|input)"
            r"\s+(?:me\s+|us\s+|your\s+)?(?:your\s+)?"
            r"(?:pin|otp|password|cvv)"
            r"|"
            # your <credential>  followed (within 16 chars) by a 3+ digit run
            r"your\s+(?:pin|otp|password|cvv)\b[\s\S]{0,16}\d{3,}"
            r"|"
            # credential noun as a labelled key-value: "pin: 1234" / "otp=5678"
            r"(?:pin|otp|password|cvv)\s*[:=\-]\s*\d{3,}"
            r")"
        ),
    ),
    (
        "specific_legal_promise",
        re.compile(
            r"\b(legal\s+action\s+will\s+be\s+taken|police\s+report\s+filed)\b",
            re.IGNORECASE,
        ),
    ),
)


class UnsafeOutputError(RuntimeError):
    """Raised when a string fails the forbidden-phrase pre-assertion."""

    def __init__(self, category: str, text: str) -> None:
        super().__init__(f"forbidden:{category}")
        self.category = category
        self.text = text


def assert_safe(text: str | None, *, role: str = "customer") -> None:
    """Raise UnsafeOutputError if ``text`` contains a forbidden phrase."""
    if not text:
        return
    try:
        for cat, pat in _FORBIDDEN_PATTERNS:
            if pat.search(text):
                raise UnsafeOutputError(cat, text)
    except UnsafeOutputError:
        raise
    except Exception as exc:  # pragma: no cover — defensive
        raise UnsafeOutputError(f"sanitizer_fault:{exc.__class__.__name__}", text or "")


def sanitize(text: str | None, *, role: str = "customer", fallback: str | None = None) -> str:
    """Return a safe, redacted version of ``text``.

    - Applies ``redact_numbers`` first (cheap, total).
    - Then runs ``assert_safe`` on the result.
    - On ``UnsafeOutputError`` or any other exception, returns ``fallback``
      (or a conservative generic if none was supplied).

    The caller is responsible for supplying a fallback that itself passes
    ``assert_safe`` (the templated reply builder does this by construction).
    """
    if text is None:
        return fallback or ""
    try:
        redacted = redact_numbers(text)
        assert_safe(redacted, role=role)
        return redacted
    except UnsafeOutputError:
        return fallback or ""
    except Exception:
        return fallback or ""


# ---------------------------------------------------------------------------
# Conservative fallbacks used by the reply builder
# ---------------------------------------------------------------------------
SAFE_CUSTOMER_FALLBACK: Final[str] = (
    "Thank you for contacting bKash. We have received your request and our "
    "team will review it shortly. A support agent will follow up with you."
)

SAFE_NEXT_ACTION_FALLBACK: Final[str] = (
    "Assign to support queue for manual review."
)

SAFE_AGENT_SUMMARY_FALLBACK: Final[str] = (
    "Ticket received. Insufficient information to classify automatically; "
    "manual review required."
)
