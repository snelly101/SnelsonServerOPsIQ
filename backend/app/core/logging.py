"""Structured JSON logging with secret scrubbing."""
from __future__ import annotations

import logging
import re
import sys

import structlog

from app.core.config import get_settings

_SECRET = re.compile(r"(secret|password|passwd|token|authorization|api[_-]?key|cookie|credential)", re.I)


def _scrub(_logger, _name, event_dict):
    for k in list(event_dict):
        if _SECRET.search(k):
            event_dict[k] = "***"
    return event_dict


def configure_logging() -> None:
    level = getattr(logging, get_settings().log_level.upper(), logging.INFO)
    logging.basicConfig(stream=sys.stdout, level=level, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs may carry identifiers
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars, structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True), _scrub,
            structlog.processors.format_exc_info, structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=True,
    )
