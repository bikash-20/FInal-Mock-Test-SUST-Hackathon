"""Pytest configuration & shared fixtures.

Goals:
    * No network I/O — every test is hermetic.
    * Reset the process-wide idempotency cache between tests so one test
      cannot leak state into another.
    * Provide a FastAPI TestClient pre-wired with the same lifespan
      that production runs.
"""
from __future__ import annotations

import os

# Ensure settings read defaults (not whatever the developer has in .env)
os.environ.setdefault("CLASSIFIER_BACKEND", "rule")
os.environ.setdefault("LOG_JSON", "0")
os.environ.setdefault("IDEMPOTENCY_MAX", "128")
os.environ.setdefault("IDEMPOTENCY_TTL_SEC", "60")

import pytest
from fastapi.testclient import TestClient

from app.core.middleware import reset_idempotency_cache_for_tests
from app.main import app


@pytest.fixture(autouse=True)
def _reset_cache():
    reset_idempotency_cache_for_tests()
    yield
    reset_idempotency_cache_for_tests()


@pytest.fixture()
def client() -> TestClient:
    # The TestClient runs the lifespan, so logging config and warmup fire once.
    with TestClient(app) as c:
        yield c