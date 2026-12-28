"""Which apps open on the user's live screen instead of a hidden desktop (B21): learned from launch_app, kept in
ScreensSettings.app_memory_file so the next launch on a hidden desktop is refused at once instead of popping up again."""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from .settings import screens_settings

_LOCK = threading.Lock()


def _key(executable: str) -> str:
    return executable.replace("/", "\\").rsplit("\\", 1)[-1].lower()


def _load() -> dict[str, Any]:
    try:
        return json.loads(screens_settings().app_memory_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def live_only(executable: str) -> dict[str, Any] | None:
    return _load().get(_key(executable))


def remember(executable: str, escaped: list[dict[str, Any]]) -> None:
    path = screens_settings().app_memory_file
    with _LOCK:
        data = _load()
        data[_key(executable)] = {"app": _key(executable), "seen": time.strftime("%Y-%m-%d"),
                                  "opened_as": [w.get("process") for w in escaped]}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")


if __name__ == "__main__":
    assert _key("C:/Windows/System32/CALC.exe") == "calc.exe" and _key("calc.exe") == "calc.exe"
    print("apps self-check: PASS")
