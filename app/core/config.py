"""Application configuration via pydantic-settings.

Environment-only — no secrets are read from disk. The .env file is loaded by
docker-compose or the developer's shell, never by the running container.

Defaults are chosen so a fresh ``uvicorn app.main:app`` with no env still
starts cleanly on port 8000 with the deterministic rule-based backend.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read-once at process start; mutated only via env reload (not done here)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Server ---
    host: str = "0.0.0.0"
    port: int = 8000
    workers: int = 2

    # --- Classifier backend ---
    classifier_backend: Literal["rule", "llm"] = "rule"

    # --- Logging ---
    log_json: bool = True

    # --- Health / Reliability ---
    health_mem_max_mb: int = 350
    request_budget_ms: int = 15_000

    # --- Idempotency cache ---
    idempotency_max: int = 2048
    idempotency_ttl_sec: int = 600


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-singleton Settings; lru_cache guarantees single parse."""
    return Settings()