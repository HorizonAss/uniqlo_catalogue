"""Logging setup: console + rotating file, no secrets in log records."""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

_FMT = "%(asctime)s %(levelname)-7s %(name)-24s %(message)s"
_DATEFMT = "%Y-%m-%dT%H:%M:%S"


def configure_logging(level: str = "INFO", log_file: Path | None = None) -> logging.Logger:
    """Configure the root logger once and return the crawler logger."""
    logger = logging.getLogger("uniqlo")
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    logger.handlers.clear()
    logger.propagate = False

    stream = logging.StreamHandler(stream=sys.stderr)
    stream.setFormatter(logging.Formatter(_FMT, _DATEFMT))
    logger.addHandler(stream)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        rotating = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=8 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        rotating.setFormatter(logging.Formatter(_FMT, _DATEFMT))
        logger.addHandler(rotating)

    return logger


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"uniqlo.{name}")
