"""Tiny append-only event feed, shared by writer (terminal runner) and reader
(the live viewer) across process boundaries via one JSONL file under LOGS_DIR.

Values written here must already be redacted by the caller; nothing is redacted
here. Bounded: the file is trimmed to the most recent events once it grows past
MAX_BYTES, so it can never fill the disk.
"""
from __future__ import annotations

import json
import threading
import time

from .paths import LOGS_DIR

FEED = LOGS_DIR / "terminal_feed.jsonl"
MAX_BYTES = 256 * 1024
KEEP_LINES = 400
_lock = threading.Lock()


def emit(kind: str, **data) -> None:
    line = json.dumps({"ts": time.time(), "kind": kind, **data}, ensure_ascii=False, default=str)
    with _lock:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with open(FEED, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        if FEED.stat().st_size > MAX_BYTES:
            kept = FEED.read_text(encoding="utf-8", errors="replace").splitlines()[-KEEP_LINES:]
            FEED.write_text("\n".join(kept) + "\n", encoding="utf-8")


def tail(limit: int = 80) -> list[dict]:
    try:
        lines = FEED.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out
