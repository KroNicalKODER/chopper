"""Copied text: browser_copy_text keeps an element's whole text here, in memory only, and a later step puts it anywhere
with {{copied:<name>}} (typed into a page, saved to a file). A replay has its own set, so parallel runs never mix."""
from __future__ import annotations

import re
import threading
from contextvars import ContextVar

NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
REF_RE = re.compile(r"\{\{copied:([a-z][a-z0-9_]{0,39})\}\}")

_shared: dict[str, str] = {}  # what the agent copied itself, plus the texts of its finished replays
_run: ContextVar[dict[str, str] | None] = ContextVar("chopper_run_clips", default=None)
_lock = threading.Lock()


def use(clips: dict[str, str] | None):
    """Make these the current texts on this thread (a replay's own); returns the token for reset()."""
    return _run.set(clips)


def reset(token) -> None:
    _run.reset(token)


def _current() -> dict[str, str]:
    run = _run.get()
    return _shared if run is None else run


def put(name: str, text: str) -> None:
    with _lock:
        _current()[name] = text


def publish(clips: dict[str, str]) -> None:
    with _lock:
        _shared.update(clips)


def missing(text: str) -> list[str]:
    return sorted({n for n in REF_RE.findall(text) if n not in _current()})


def fill(text: str) -> str:
    """One pass: whatever the copied text itself holds is never looked up again."""
    return REF_RE.sub(lambda m: _current()[m.group(1)], text)


if __name__ == "__main__":
    put("a", "x {{vault:k}} {{copied:b}}")
    assert fill("<{{copied:a}}>") == "<x {{vault:k}} {{copied:b}}>" and missing("{{copied:zz}} {{copied:a}}") == ["zz"]
    t = use({"a": "run"})
    assert fill("{{copied:a}}") == "run"
    reset(t)
    assert fill("{{copied:a}}").startswith("x ")
    print("clips self-check: PASS")
