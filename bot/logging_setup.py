"""Structured logs (NFR-6): human-readable stderr + JSON lines file per component, rotated daily."""

from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger


def setup_logging(component: str, log_dir: Path | None = None, level: str = "INFO", file_level: str = "INFO") -> None:
    """stderr at `level`; logs/<component>.jsonl at `file_level` (DEBUG logs every MT5 call: ~700 MB/day),
    rotated daily, gzip-compressed, kept 30 days."""
    logger.remove()
    logger.add(sys.stderr, level=level,
               format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <7}</level> | "
                      "<cyan>{name}</cyan> | {message}")
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        logger.add(log_dir / f"{component}.jsonl", level=file_level, serialize=True, rotation="00:00",
                   retention="30 days", compression="gz", enqueue=True)
