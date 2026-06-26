"""Bangla / Banglish numeral and amount normalization.

Customer complaints arrive in English, Bengali script, or Latin-script
"Banglish" (transliteration). The agent needs the integer BDT amount
regardless of how the customer typed it. We normalize:

    "5,000 taka"        -> [5000]
    "5000tk"            -> [5000]
    "৫০০০ টাকা"         -> [5000]
    "আমি পাঁচ হাজার টাকা পাঠিয়েছি"  -> [5000]
    "panch hazar taka"  -> [5000]
    "twenty thousand"   -> [20000]

Implementation is deterministic, zero-dependency, and bounded to the
small finite lexicon of common Bangla number words plus unit words
(shat, hajar, lakh, koti). Anything we cannot resolve falls through
to the Arabic-digit regex.
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# Bangla digits (U+09E6..U+09EF)
# ---------------------------------------------------------------------------
_BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

# ---------------------------------------------------------------------------
# Word->int lookup for Bangla & Banglish (small, finite lexicon)
# ---------------------------------------------------------------------------
_WORD_UNITS: dict[str, int] = {
    # English
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fourty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    # Bangla (Roman transliteration)
    "ek": 1, "dui": 2, "do": 2, "tin": 3, "char": 4, "panch": 5, "panch": 5,
    "cho": 6, "sat": 7, "aath": 8, "noy": 9, "dosh": 10,
    "baro": 12, "tredosh": 13, "choydosh": 14, "pondosh": 15,
    "sholdosh": 16, "shatodosh": 17, "ataro": 18, "unish": 19,
    "bish": 20, "tirish": 30, "chollish": 40, "pachash": 50,
    "shat": 100, "hazar": 1000, "hajjar": 1000, "thousand": 1000,
    "thousands": 1000,
    "lakh": 100000, "lac": 100000, "lacks": 100000,
    "koti": 10000000, "crore": 10000000, "crores": 10000000,
    "million": 1000000, "millions": 1000000,
    # Bangla native
    "এক": 1, "দুই": 2, "তিন": 3, "চার": 4, "পাঁচ": 5, "ছয়": 6,
    "সাত": 7, "আট": 8, "নয়": 9, "দশ": 10, "বিশ": 20, "ত্রিশ": 30,
    "চল্লিশ": 40, "পঞ্চাশ": 50, "ষাট": 60, "সত্তর": 70, "আশি": 80,
    "নব্বই": 90, "শত": 100, "হাজার": 1000, "লাখ": 100000, "কোটি": 10000000,
}

# Words that strongly imply "a BDT amount follows" — used to weight
# extracted candidates even when no digit is present in that phrase.
# (Not strictly required by matcher, but useful for completeness.)

# ---------------------------------------------------------------------------
# Token pattern (Bangla unicode block OR Latin word)
# ---------------------------------------------------------------------------
_TOKEN_RE = re.compile(r"[\u0980-\u09FF]+|[A-Za-z]+")

# ---------------------------------------------------------------------------
# Arabic digit amount (with optional thousand separators + taka suffix)
# ---------------------------------------------------------------------------
_ARABIC_AMOUNT_RE = re.compile(
    # NOTE: alternation order matters — Python's re is leftmost-first.
    # We must try the long plain run before the 1-3-digit-with-separators
    # alternative, otherwise "5000" gets captured as "500" because the
    # \d{1,3} alternative succeeds greedily at 3 chars and the engine never
    # backtracks to consider the longer \d{2,7} alternative.
    r"(?<!\d)(\d{2,7}|\d{1,3}(?:[,\s]\d{2,3}){1,3})(?:\s*(?:taka|tk|টাকা|taaka))?",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Currency-word phrase (e.g. "five thousand taka", "panch hazar")
# Tokens must be within WORD_UNITS or be one of the scale words.
# ---------------------------------------------------------------------------
_WORD_AMOUNT_RE = re.compile(
    r"\b([a-z\u0980-\u09FF]+(?:\s+[a-z\u0980-\u09FF]+){0,4})\s*(taka|tk|টাকা|taaka)\b",
    re.IGNORECASE,
)


def _bangla_to_ascii(text: str) -> str:
    """Convert Bangla digit characters to ASCII digits in-place."""
    return text.translate(_BANGLA_DIGITS)


def _words_to_int(tokens: list[str]) -> int | None:
    """Resolve a small token sequence to an integer using WORD_UNITS.

    Supports compositions like "five thousand", "panch hazar",
    "দুই লাখ", "twenty five thousand".
    """
    if not tokens:
        return None
    # Strip noise tokens we cannot interpret.
    clean = [t.lower() for t in tokens if t.lower() in _WORD_UNITS]
    if not clean:
        return None

    # Indian/Bangla scale composition (lakh/koti). Process largest scale
    # first, then fold remainders into accumulator.
    parts = list(clean)
    total = 0
    current = 0

    # Walk left-to-right with these rules:
    #   - unit (<100)   -> current += n
    #   - 100 (shat)    -> current *= 100
    #   - 1000 (hazar)  -> total += current * 1000 ; current = 0
    #   - 100000 (lakh) -> total += current * 100000 ; current = 0
    #   - 10000000 (koti) -> total += current * 10000000 ; current = 0
    for w in parts:
        v = _WORD_UNITS[w]
        if v >= 100_000:
            # lakh / crore / koti / million — multiplier scale
            base = current if current else 1
            total += base * v
            current = 0
        elif v == 1000:
            current *= 1000
            total += current
            current = 0
        elif v == 100:
            current *= 100
        else:
            current += v
    total += current
    return total if total > 0 else None


def extract_amounts(text: str) -> list[int]:
    """Return all candidate BDT amounts mentioned in `text`.

    Strategy:
        1. Convert Bangla digits to ASCII.
        2. Scan Arabic-digit amounts (with optional thousand separators).
        3. Scan word-phrase amounts ("five thousand taka").
        4. De-duplicate & sort (largest first is not assumed; matcher
           decides based on context).
    """
    if not text:
        return []
    ascii_text = _bangla_to_ascii(text)
    amounts: list[int] = []

    # 1) Arabic digit amounts
    for m in _ARABIC_AMOUNT_RE.finditer(ascii_text):
        raw = m.group(1)
        try:
            digits = int(re.sub(r"[,\s]", "", raw))
        except ValueError:
            continue
        # Filter noise: pure 2-3 digit numbers under 50 are usually
        # times/dates; only keep if there's a taka cue or the number is
        # a plausible BDT amount (>= 100). We accept anything >= 100 to
        # be conservative — the matcher will downweight false positives.
        if digits >= 100 or any(
            kw in ascii_text[max(0, m.start() - 12): m.end() + 12].lower()
            for kw in ("taka", "tk", "টাকা", "taaka")
        ):
            amounts.append(digits)

    # 2) Word-phrase amounts
    for m in _WORD_AMOUNT_RE.finditer(ascii_text):
        phrase = m.group(1)
        tokens = _TOKEN_RE.findall(phrase)
        v = _words_to_int(tokens)
        if v and v >= 1:
            amounts.append(v)

    # De-duplicate while preserving order
    seen: set[int] = set()
    out: list[int] = []
    for a in amounts:
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


# ---------------------------------------------------------------------------
# Phone-number extraction (lightweight, used by matcher)
# ---------------------------------------------------------------------------
_PHONE_RE = re.compile(r"(?:\+?88)?01[3-9]\d{8}|\+?88?\d{10,13}")

# Transaction-id-like literal mentions in text
_TXID_HINT_RE = re.compile(r"\b[A-Z]{2,5}[-_]?\d{3,}\b|\bT[-_]?\d{2,}\b", re.IGNORECASE)


def extract_phones(text: str) -> list[str]:
    """Extract candidate phone numbers from `text` (Bangla digits normalized)."""
    if not text:
        return []
    ascii_text = _bangla_to_ascii(text)
    return [m.group(0) for m in _PHONE_RE.finditer(ascii_text)]


def extract_txid_hints(text: str) -> list[str]:
    """Extract transaction-id-shaped tokens from `text`."""
    if not text:
        return []
    return [m.group(0).upper() for m in _TXID_HINT_RE.finditer(text)]