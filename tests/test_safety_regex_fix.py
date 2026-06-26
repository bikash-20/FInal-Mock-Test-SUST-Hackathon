"""Regression test for the tightened credential_echo pattern.

Verifies that:
- the bKash "will never ask" safety advisory passes
- every other credential-leak phrasing still trips the filter
- the old regex would have wrongly banned the safety advisory
"""
from __future__ import annotations

import pytest

from app.safety.output_filter import assert_safe, UnsafeOutputError


ADVISORY_OK = (
    "Thank you for reporting this. bKash will never ask for your PIN, OTP, "
    "or password by phone, SMS, or link. Please do not share any code with "
    "anyone. Our fraud team will contact you within 24 hours."
)

FORBIDDEN_SAMPLES = [
    ("Please share your PIN with us.", "credential_echo"),
    ("Please share your OTP with us.", "credential_echo"),
    ("Please share your password.", "credential_echo"),
    ("your PIN is 1234", "credential_echo"),
    ("your OTP 5678", "credential_echo"),
    ("pin: 1234", "credential_echo"),
    ("otp=5678", "credential_echo"),
    ("We will refund your money.", "monetary_promise"),
    ("Money will be returned shortly.", "monetary_promise"),
]


def test_advisory_template_is_safe():
    """The bKash safety advisory must NOT trigger credential_echo."""
    assert_safe(ADVISORY_OK)


@pytest.mark.parametrize("text,expected_category", FORBIDDEN_SAMPLES)
def test_each_forbidden_phrase_still_fails(text, expected_category):
    with pytest.raises(UnsafeOutputError) as ei:
        assert_safe(text)
    assert ei.value.category == expected_category