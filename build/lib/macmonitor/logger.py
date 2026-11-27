"""Rotating structured logging for MacMonitor v2."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import LoggingConfig


def setup_logger(
    cfg: LoggingConfig | None = None,
    name: str = "macmonitor",
    console: bool = True,
) -> logging.Logger:
    """Configure and return the MacMonitor logger with rotating file output."""
    cfg = cfg or LoggingConfig()
    logger = logging.getLogger(name)
    level = getattr(logging, cfg.level.upper(), logging.INFO)
    logger.setLevel(level)

    if logger.handlers:
        return logger

    fmt = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        log_dir = Path(cfg.log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "macmonitor.log",
            maxBytes=cfg.max_bytes,
            backupCount=cfg.backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(fmt)
        file_handler.setLevel(level)
        logger.addHandler(file_handler)
    except OSError:
        # Fall back to console-only logging if log directory is unwritable.
        pass

    if console:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(fmt)
        stream_handler.setLevel(level)
        logger.addHandler(stream_handler)

    logger.propagate = False
    return logger
