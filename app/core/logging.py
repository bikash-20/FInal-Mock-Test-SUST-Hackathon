"""Structured logging with structlog + contextvars.

Two renderers are supported:
    * ``LOG_JSON=1`` (default in prod): one-line JSON per event to stdout.
    * ``LOG_JSON=0`` (local dev): colored console renderer.

Context binding:
    * ``bind_request_context(request_id, ticket_id)`` — used by middleware.
    * ``clear_request_context()`` — used at the end of every request.

The "x-request-id" header is propagated into every log line so an
operator can grep a single request across all log entries.
"""
from __future__ import annotations

import logging
import sys
from contextvars import ContextVar
from typing import Any

import structlog

from .config import get_settings


# ---------------------------------------------------------------------------
# ContextVars — bind per-request metadata without threading it manually
# ---------------------------------------------------------------------------
_request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
_ticket_id_var: ContextVar[str | None] = ContextVar("ticket_id", default=None)


def current_request_id() -> str | None:
    return _request_id_var.get()


def current_ticket_id() -> str | None:
    return _ticket_id_var.get()


def bind_request_context(*, request_id: str | None, ticket_id: str | None = None) -> None:
    if request_id:
        _request_id_var.set(request_id)
    if ticket_id is not None:
        _ticket_id_var.set(ticket_id)


def clear_request_context() -> None:
    _request_id_var.set(None)
    _ticket_id_var.set(None)


# ---------------------------------------------------------------------------
# structlog configuration — called once at app startup
# ---------------------------------------------------------------------------
def configure_logging() -> None:
    """Idempotent. Safe to call from lifespan startup."""
    settings = get_settings()
    is_json = bool(settings.log_json)

    # Lower the noise floor: uvicorn already emits access logs; we add the
    # request_id context via our middleware by binding into contextvars that
    # structlog reads via merge_contextvars.
    timestamper = structlog.processors.TimeStamper(fmt="iso", utc=True)

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        timestamper,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if is_json:
        renderer = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=True)

    structlog.configure(
        processors=[
            *shared_processors,
            # Drop _record & _from_structlog after we've used them
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # Reconfigure the stdlib root logger so uvicorn's own lines inherit
    # the request_id from contextvars too.
    handler = logging.StreamHandler(sys.stdout)
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
        foreign_pre_chain=shared_processors,
    )
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)

    # Quiet down third-party loggers we don't want at INFO
    for noisy in ("uvicorn.access",):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name) if name else structlog.get_logger()