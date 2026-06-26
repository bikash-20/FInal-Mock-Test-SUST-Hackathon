"""Normalizer tests — Bangla/Banglish amount extraction.

These tests protect the DeepMind "numeral normalizer" optimization. The
matcher relies on extract_amounts() to bridge the gap between what the
customer typed and what the rule-based investigator compares against.
"""
from __future__ import annotations

from app.evidence.normalizer import (
    _bangla_to_ascii,
    extract_amounts,
    extract_phones,
    extract_txid_hints,
)


def test_arabic_digit_with_taka():
    assert 5000 in extract_amounts("I sent 5000 taka to the merchant.")
    assert 5000 in extract_amounts("5000tk charged twice")


def test_arabic_digit_with_thousand_separator():
    assert 5000 in extract_amounts("I paid 5,000 BDT yesterday.")


def test_bangla_digits_in_text():
    assert 5000 in extract_amounts("আমি ৫০০০ টাকা পাঠিয়েছি")


def test_banglish_words():
    # "panch hazar" = 5000
    out = extract_amounts("ami panch hazar taka pathiechi")
    assert 5000 in out


def test_english_word_amount():
    out = extract_amounts("I sent five thousand taka")
    assert 5000 in out


def test_word_amount_with_lakh():
    # "dui lakh" = 200_000
    out = extract_amounts("merchant owes me dui lakh taka")
    assert 200_000 in out


def test_word_amount_with_koti():
    out = extract_amounts("ek koti taka transfer korte chai")
    assert 10_000_000 in out


def test_amounts_dedup_and_preserve_order():
    out = extract_amounts("5000 taka and 5000tk again")
    assert out.count(5000) == 1


def test_short_numbers_below_threshold_filtered():
    # Plain 2-digit numbers without taka context should be filtered.
    out = extract_amounts("call me at 42")
    assert 42 not in out


def test_short_numbers_with_taka_kept():
    # Edge: 50 taka IS a real complaint amount; taka kw present, keep.
    out = extract_amounts("only 50 taka was charged but I didn't ask")
    assert 50 in out


def test_phone_extraction_bd_format():
    out = extract_phones("my number 01712345678")
    assert "01712345678" in out


def test_phone_extraction_with_country_code():
    out = extract_phones("call +8801712345678 please")
    assert any("01712345678" in p.replace("+88", "").replace("88", "") or p.endswith("01712345678") or "1712345678" in p for p in out)


def test_txid_extraction_uppercased():
    out = extract_txid_hints("please check TXN12345 and T-99")
    assert any(x.endswith("12345") for x in out)
    assert "T-99" in out or "T99" in out


def test_bangla_to_ascii_translation():
    assert _bangla_to_ascii("০১২৩৪৫৬৭৮৯") == "0123456789"


def test_empty_text_returns_empty():
    assert extract_amounts("") == []
    assert extract_phones("") == []
    assert extract_txid_hints("") == []


def test_unicode_safe_with_garbage():
    # Should never crash
    assert isinstance(extract_amounts("\u0000\xff\xfe garbage"), list)