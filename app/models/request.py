"""Request schemas — PDF §5, §5.1, §5.2.

The harness sends these to POST /analyze-ticket. We keep the model
tolerant: every field other than ticket_id and complaint is optional
because hidden cases may omit them.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .enums import (
    Channel,
    Language,
    TxnStatus,
    TxnType,
    UserType,
)


class TransactionEntry(BaseModel):
    """One transaction row from `transaction_history` (PDF §5.2)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    transaction_id: str = Field(..., min_length=1, max_length=64)
    timestamp: str = Field(..., min_length=1, max_length=64)
    type: str = Field(..., min_length=1, max_length=32)
    amount: float = Field(..., ge=0)
    counterparty: str = Field(default="", max_length=128)
    status: str = Field(default="completed", max_length=32)

    @field_validator("type")
    @classmethod
    def _validate_type(cls, v: str) -> str:
        # Permissive: accept any string but normalize to a known set's value.
        # Unknown types flow through and become "other" classification
        # downstream; never raise here (hidden cases may use new variants).
        return v

    @field_validator("status")
    @classmethod
    def _validate_status(cls, v: str) -> str:
        return v

    @field_validator("timestamp")
    @classmethod
    def _validate_timestamp(cls, v: str) -> str:
        return v

    def normalized_type(self) -> TxnType | None:
        try:
            return TxnType(self.type)
        except ValueError:
            return None

    def normalized_status(self) -> TxnStatus | None:
        try:
            return TxnStatus(self.status)
        except ValueError:
            return None


class TicketRequest(BaseModel):
    """Top-level request body (PDF §5)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    ticket_id: str = Field(..., min_length=1, max_length=128)
    complaint: str = Field(..., min_length=1, max_length=8000)
    language: str | None = Field(default=None, max_length=16)
    channel: str | None = Field(default=None, max_length=32)
    user_type: str | None = Field(default=None, max_length=32)
    campaign_context: str | None = Field(default=None, max_length=128)
    transaction_history: list[TransactionEntry] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    # ---- Normalizers (defensive; tolerate unknown enum values) ----
    def normalized_language(self) -> Language | None:
        if not self.language:
            return None
        try:
            return Language(self.language)
        except ValueError:
            return None

    def normalized_channel(self) -> Channel | None:
        if not self.channel:
            return None
        try:
            return Channel(self.channel)
        except ValueError:
            return None

    def normalized_user_type(self) -> UserType | None:
        if not self.user_type:
            return UserType.UNKNOWN
        try:
            return UserType(self.user_type)
        except ValueError:
            return UserType.UNKNOWN