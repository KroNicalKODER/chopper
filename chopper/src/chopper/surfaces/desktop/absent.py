"""Stands in for session.py where there is no desktop backend (macOS, Linux): nothing is ever open."""
from __future__ import annotations

from typing import Any, NoReturn

from ...core.errors import ChopperError, Code
from ...core.paths import LOGS_DIR

HANDED: list[str] = []
HANDED_DIR = LOGS_DIR / "screens"


def get(session_id: str) -> NoReturn:
    raise ChopperError(Code.SESSION, "desktop automation works on Windows only for now")


def end_all_sessions() -> list[dict[str, Any]]:
    return []
