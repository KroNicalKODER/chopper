"""Copied text: browser_copy_text keeps an element's whole text here, in memory only, and a later step puts it anywhere
with {{copied:<name>}} (typed into a page, saved to a file, given to a program). A replay has its own set and its own folder
({{run:folder}}), so parallel runs never mix."""
from __future__ import annotations

import re
import secrets
import threading
import time
from contextvars import ContextVar
from pathlib import Path

from .paths import DATA_DIR
from .settings import profile_settings

NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
REF_RE = re.compile(r"\{\{copied:([a-z][a-z0-9_]{0,39})\}\}")

_shared: dict[str, str] = {}  # what the agent copied itself, plus the texts of its finished replays
_run: ContextVar[dict[str, str] | None] = ContextVar("chopper_run_clips", default=None)
_lock = threading.Lock()

FOLDER = "{{run:folder}}"
_own_folder: ContextVar[Path | None] = ContextVar("chopper_run_folder", default=None)
_job_folder: list[Path] = []  # the agent's own work outside a replay


def files_dir() -> Path:
    return Path(profile_settings().files_dir or DATA_DIR / "files")


def new_folder() -> Path:
    """A folder of its own for one run; made when first used."""
    return files_dir() / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def folder() -> Path:
    own = _own_folder.get()
    if own is None:
        with _lock:
            if not _job_folder:
                _job_folder.append(new_folder())
            own = _job_folder[0]
    own.mkdir(parents=True, exist_ok=True)
    return own


def end_job() -> None:
    _job_folder.clear()


def use(clips: dict[str, str] | None, folder: Path | None = None):
    """Make these the current texts and folder on this thread (a replay's own); returns the token for reset()."""
    return _run.set(clips), _own_folder.set(folder)


def reset(token) -> None:
    _run.reset(token[0])
    _own_folder.reset(token[1])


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
