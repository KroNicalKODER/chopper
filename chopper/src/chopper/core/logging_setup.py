from __future__ import annotations

import logging
import sys
from pathlib import Path

_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"


class _RedactionFilter(logging.Filter):
    """Scrub secrets/vault values from every log record. Uses the model-free
    deterministic redactor (names are not caught here); logs are high-volume and
    loading spaCy per record is not worth it."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            from .redaction import deterministic_redactor
            record.msg = deterministic_redactor().redact(record.getMessage())
            record.args = ()
        except Exception:
            record.msg = "***REDACTED (log scrub failed)***"
            record.args = ()
        return True


_REDACTION_FILTER = _RedactionFilter()


def get_logger(
    name: str,
    log_file: Path | None = None,
    *,
    stream: bool = False,
) -> logging.Logger:
    """Logger that never writes to stdout: stdout is the JSONL IPC channel."""
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers.clear()
    logger.filters.clear()
    logger.addFilter(_REDACTION_FILTER)
    formatter = logging.Formatter(_FORMAT)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_file, mode="a", encoding="utf-8")
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    if stream:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    return logger
