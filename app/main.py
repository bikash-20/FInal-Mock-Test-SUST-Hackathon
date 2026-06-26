"""FastAPI application entry point.

Run locally:
    uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2

Run in container:
    CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]

The application uses a lifespan context to:
    * configure structured logging before uvicorn starts emitting access logs
    * warm the investigator strategy (avoids first-request latency spike)
    * print a one-line "service_ready" banner so docker-compose healthchecks
      can wait for it without polling /health in a tight loop
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .api.analyze import router as analyze_router
from .api.health import router as health_router
from .core.config import get_settings
from .core.logging import configure_logging, get_logger
from .core.middleware import RequestContextMiddleware
from .investigator.base import select_strategy

# ---------------------------------------------------------------------------
# Logging — must be configured before uvicorn emits its access logs
# ---------------------------------------------------------------------------
configure_logging()
_LOGGER = get_logger("main")


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    # Warm the strategy so the first request doesn't pay the factory cost.
    try:
        _ = select_strategy(settings.classifier_backend)
        _LOGGER.info(
            "service_ready",
            classifier_backend=settings.classifier_backend,
            host=settings.host,
            port=settings.port,
        )
    except Exception as exc:  # pragma: no cover — defensive
        _LOGGER.error("service_warmup_failed", error=str(exc))
    yield
    _LOGGER.info("service_shutdown")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = FastAPI(
    title="QueueStorm Investigator",
    description="bKash SUST Codex Community Hackathon 2026 — Preliminary microservice.",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
    openapi_url="/openapi.json",
)

# Middleware order matters: the LAST added runs FIRST. We want
# RequestContextMiddleware to be the outermost wrapper so every other
# middleware/handler sees the bound contextvars.
app.add_middleware(RequestContextMiddleware)

# Routers
app.include_router(health_router)
app.include_router(analyze_router)


# ---------------------------------------------------------------------------
# Exception handlers — sanitized JSON, never a stack trace to the client
# ---------------------------------------------------------------------------
@app.exception_handler(RequestValidationError)
async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default 422 is correct, but we flatten to a simpler shape
    # and omit input/ctx to avoid leaking PII (the complaint field often
    # contains the customer's own text).
    _LOGGER.warning(
        "fastapi_validation_error",
        path=request.url.path,
        method=request.method,
        errors_count=len(exc.errors()),
    )
    return JSONResponse(
        status_code=422,
        content={
            "error": "validation_error",
            "detail": [
                {"loc": list(e.get("loc", [])), "msg": e.get("msg", "")}
                for e in exc.errors()
            ],
        },
    )


@app.exception_handler(Exception)
async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
    # Last-resort net: never let an uncaught exception reach the client as
    # a 500 with a traceback. Log it; return a safe JSON envelope.
    _LOGGER.error(
        "unhandled_exception",
        path=request.url.path,
        method=request.method,
        error=str(exc),
        error_type=exc.__class__.__name__,
    )
    return JSONResponse(
        status_code=500,
        content={"error": "internal_error", "detail": "An internal error occurred."},
    )