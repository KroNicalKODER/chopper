"""Outbound choke-point helpers: redact a result envelope (and any text/JSON
evidence files it points at) before it reaches the agent or is stored.

Screenshots/images are out of scope this round.
shortcut: image evidence (.png/.jpg) is left as-is; upgrade with OCR + image
redaction (see docs/DB.md open question on post-entry screenshots).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .engine import Redactor, get_redactor

_TEXT_EVIDENCE = (".txt", ".json", ".log", ".jsonl", ".csv", ".xml", ".html", ".md")


def _walk(value: Any, red: Redactor) -> Any:
    if isinstance(value, str):
        return red.redact(value)
    if isinstance(value, dict):
        keep = red.config.structural_keys
        return {k: v if k in keep and isinstance(v, str) else _walk(v, red) for k, v in value.items()}
    if isinstance(value, list):
        return [_walk(v, red) for v in value]
    if isinstance(value, tuple):
        return tuple(_walk(v, red) for v in value)
    return value


def redact_value(value: Any, redactor: Redactor | None = None) -> Any:
    """Redact free text anywhere in a JSON-like value, structural keys left alone."""
    return _walk(value, redactor or get_redactor())


def redact_result(result: dict[str, Any], redactor: Redactor | None = None) -> dict[str, Any]:
    """Redact a result envelope's data/error in place and scrub the text evidence
    files it references. Envelope scalar fields (ok, run_id, ...) are left alone."""
    red = redactor or get_redactor()
    for field in ("data", "error"):
        if result.get(field):
            result[field] = _walk(result[field], red)
    for path in result.get("evidence") or []:
        _redact_file(path, red)
    return result


def _redact_file(path: str, red: Redactor) -> None:
    p = Path(path)
    if p.suffix.lower() not in _TEXT_EVIDENCE or not p.is_file():
        return
    try:
        original = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    cleaned = None
    if p.suffix.lower() == ".json":
        try:  # same key rule as the envelope, so file and result agree
            cleaned = json.dumps(_walk(json.loads(original), red), ensure_ascii=False, indent=2)
        except ValueError:
            pass
    if cleaned is None:
        cleaned = red.redact(original)
    if cleaned is not None and cleaned != original:
        p.write_text(cleaned, encoding="utf-8")
