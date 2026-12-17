"""Application logging.

Logs are written to stdout (so Railway can collect them) and to a local
file when LOG_FILE is enabled. Secrets are never logged: callers must pass
already-sanitised values.
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_configured = False


def setup_logging(level: str | None = None, *, log_dir: str | Path | None = None) -> logging.Logger:
    """Configure root logging once and return the application logger."""
    global _configured
    root = logging.getLogger()
    if _configured:
        return logging.getLogger("bot")

    resolved = (level or os.getenv("LOG_LEVEL", "INFO")).upper()
    root.setLevel(resolved)

    formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    root.addHandler(stream)

    if log_dir is not None:
        path = Path(log_dir)
        path.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            path / "bot.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    # Keep noisy third-party loggers readable.
    logging.getLogger("aiogram").setLevel(resolved)
    logging.getLogger("httpx").setLevel(max(logging.WARNING, logging.getLevelName(resolved)))
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

    _configured = True
    return logging.getLogger("bot")


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
