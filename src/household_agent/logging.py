"""Structured logging configuration."""

import logging
import sys
from typing import TextIO

import structlog
from structlog.typing import Processor


def configure_logging(
    level: str = "INFO", json_logs: bool = True, *, stream: TextIO | None = None
) -> None:
    output = stream or sys.stdout
    logging.basicConfig(stream=output, level=getattr(logging, level.upper(), logging.INFO))
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.add_log_level,
        structlog.processors.StackInfoRenderer(),
    ]
    processors.append(
        structlog.processors.JSONRenderer()
        if json_logs
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=output),
        cache_logger_on_first_use=True,
    )
