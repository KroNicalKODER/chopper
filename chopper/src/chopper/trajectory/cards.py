"""A Chop's card: what the agent needs to pick it, or to see that it does not fit. Built from the recorded steps."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from ..core import guard
from ..core.redaction import get_redactor
from ..db.store import StepSpec, VersionView
from . import contract
from .record import param_names

_NAME = re.compile(r'"(.*)"$')


def browser_windows(steps: list[StepSpec]) -> set[str]:
    """Recorded window names; more than one means the Chop cannot run inside a single given window."""
    return {s.inputs.get("window") or "main" for s in steps if s.surface == "browser" and s.action != "wikipedia"}


def may_send(s: StepSpec) -> bool:
    if (s.preconditions or {}).get("requires_approval") or s.inputs.get("submit") or s.inputs.get("key") == "Enter":
        return True
    ref = s.inputs.get("ref") if s.action in ("browser_click", "browser_check") else s.inputs.get("query")
    el = ((ref or {}).get("$element") or ((ref or {}).get("ref") or {}).get("$element")
          if isinstance(ref, dict) and not isinstance(ref.get("ref"), str) else None) or {}
    m = _NAME.search(str(el.get("path", "")).rsplit(" > ", 1)[-1])
    return bool(m and guard.risky_word(m.group(1)))


def card(view: VersionView, title: str, directions: str | None) -> dict[str, Any]:
    first = next((s.inputs.get("url") for s in view.steps if s.action == "browser_navigate"), None)
    red = get_redactor()
    return {"does": title, "directions": red.redact(directions) or "", "inputs": sorted(param_names([s.inputs for s in view.steps])),
            "copies": [s.inputs["name"] for s in view.steps if s.action == "browser_copy_text"],
            "saves_file": any(s.action == "save_text" for s in view.steps),
            "starts_at": urlparse(first).hostname if isinstance(first, str) else None,
            "can_use_window": len(browser_windows(view.steps)) == 1,
            **({"one_at_a_time": why} if (why := contract.one_at_a_time(view)) else {}),
            "may_send": any(may_send(s) for s in view.steps),
            "surfaces": sorted({s.surface for s in view.steps}), "steps": len(view.steps)}
