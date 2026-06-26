"""GET /health — deep liveness probe.

Returns 200 when:
    * the process is responsive
    * the investigator factory produced a strategy successfully
    * the process RSS is under HEALTH_MEM_MAX_MB

Returns 503 with a JSON error body when any of the above fails. The Docker
HEALTHCHECK in the Dockerfile uses this endpoint with a 3s timeout.
"""
from __future__ import annotations

import os
import platform
import sys
from typing import Any

import psutil
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..core.config import get_settings
from ..core.logging import get_logger
from ..core.middleware import get_idempotency_cache
from ..investigator.base import select_strategy

router = APIRouter()
_LOGGER = get_logger("health")


@router.get("/health", include_in_schema=True)
def health() -> Any:
    settings = get_settings()
    proc = psutil.Process(os.getpid())

    # Memory probe (RSS in MB)
    rss_mb = proc.memory_info().rss / (1024 * 1024.0)
    mem_ok = rss_mb <= float(settings.health_mem_max_mb)

    # Strategy probe — the factory must succeed for the service to work.
    strategy_ok = True
    strategy_name = settings.classifier_backend
    try:
        # Probe via factory but do not retain the instance (cheap; lazy).
        _ = select_strategy(strategy_name)
    except Exception as exc:  # pragma: no cover — defensive
        strategy_ok = False
        _LOGGER.error("health_strategy_factory_failed", error=str(exc))

    healthy = mem_ok and strategy_ok
    body: dict[str, Any] = {
        "status": "ok" if healthy else "degraded",
        "version": "1.0.0",
        "classifier_backend": strategy_name,
        "python": sys.version.split(" ")[0],
        "platform": platform.platform(),
        "rss_mb": round(rss_mb, 2),
        "rss_limit_mb": settings.health_mem_max_mb,
        "memory_ok": mem_ok,
        "strategy_ok": strategy_ok,
        "idempotency_cache": get_idempotency_cache().stats(),
    }
    status_code = 200 if healthy else 503
    if not healthy:
        _LOGGER.warning("health_degraded", **body)
    return JSONResponse(status_code=status_code, content=body)
