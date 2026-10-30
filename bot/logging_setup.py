"""Structured logs (NFR-6): human-readable stderr + JSON lines file per component, rotated daily and by size."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger

MAX_FILE_BYTES = 200 * 1024 * 1024  # a DEBUG day used to reach 700 MB in one file


class DailyOrSize:
    """loguru rotation: at midnight (as rotation="00:00") or when the file would pass `max_bytes`."""

    def __init__(self, max_bytes: int = MAX_FILE_BYTES):
        self.max_bytes = max_bytes
        self._next: datetime | None = None

    def __call__(self, message, file) -> bool:
        t = message.record["time"]
        if self._next is None:
            self._next = _next_midnight(t)
        if t >= self._next:
            self._next = _next_midnight(t)
            return True
        file.seek(0, 2)
        return file.tell() + len(message) > self.max_bytes


def _next_midnight(t: datetime) -> datetime:
    return (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def setup_logging(component: str, log_dir: Path | None = None, level: str = "INFO", file_level: str = "INFO") -> None:
    """stderr at `level`; logs/<component>.jsonl at `file_level` (DEBUG logs every MT5 call; INFO has a per-minute
    summary of the calls instead), rotated daily or at MAX_FILE_BYTES, gzip-compressed, kept 30 days."""
    logger.remove()
    logger.add(sys.stderr, level=level,
               format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <7}</level> | "
                      "<cyan>{name}</cyan> | {message}")
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        logger.add(log_dir / f"{component}.jsonl", level=file_level, serialize=True, rotation=DailyOrSize(),
                   retention="30 days", compression="gz", enqueue=True)
