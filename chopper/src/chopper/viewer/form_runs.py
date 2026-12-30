"""The Run form of the Chops view: the user runs a Chop with their own values, without an agent."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from pydantic import BaseModel, Field

from ..core.osys import NO_WINDOW
from ..core.paths import LOGS_DIR
from ..core.settings import replay_settings
from ..db.store import ChopStore, VersionView
from ..surfaces.browser import surface
from ..trajectory.cards import may_send
from ..trajectory.record import param_names
from . import settings


class RunForm(BaseModel):
    slug: str = Field(min_length=1)
    rows: list[dict[str, str]] = Field(min_length=1)


_LOCK = threading.Lock()
_STATE: dict[str, dict[str, Any]] = {}  # slug -> what the page shows: state running | stopping | done, rows, results, error
_KNOWN: dict[tuple[str, int], dict[str, Any]] = {}
_PROCS: dict[str, subprocess.Popen] = {}


def inputs(view: VersionView) -> list[str]:
    """The names the Chop asks for, in the order it uses them."""
    out: dict[str, None] = {}
    for s in view.steps:
        out.update(dict.fromkeys(sorted(param_names(s.inputs))))
    return list(out)


def info(store: ChopStore, chop: dict[str, Any]) -> dict[str, Any] | None:
    """For one entry of list_chops. None: no verified version, so there is nothing to run."""
    slug, version = chop["slug"], max((v["version"] for v in chop["versions"] if v["status"] == "verified"), default=None)
    if version is None:
        return None
    if (slug, version) not in _KNOWN:  # its steps are read once: a saved version never changes
        view = store.latest_verified(slug)
        if view is None:
            return None
        _KNOWN[slug, version] = {"inputs": inputs(view), "may_send": any(may_send(s) for s in view.steps)}
    with _LOCK:
        return {**_KNOWN[slug, version], "now": dict(_STATE.get(slug) or {}) or None}


def start(store: ChopStore, body: dict, changed: Callable[[], None]) -> dict[str, Any]:
    form = RunForm.model_validate(body)
    view = store.latest_verified(form.slug)
    if view is None:
        raise ValueError("no such Chop")
    if len(form.rows) > (most := replay_settings().form_max_rows):
        raise ValueError(f"at most {most} rows at once")
    need = inputs(view)
    for n, row in enumerate(form.rows, 1):
        if set(row) - set(need):
            raise ValueError("this Chop has changed; open the form again")
        if empty := [i for i in need if not row.get(i, "").strip()]:
            raise ValueError((f"row {n}: " if len(form.rows) > 1 else "") + "fill in " + ", ".join(i.replace("_", " ") for i in empty))
    rows = [{i: row[i].strip() for i in need} for row in form.rows]
    with _LOCK:
        if (_STATE.get(form.slug) or {}).get("state") in ("running", "stopping"):
            raise ValueError("this Chop is already running")
        _STATE[form.slug] = {"state": "running", "rows": len(rows)}
    threading.Thread(target=_run, args=(form.slug, rows, any(s.surface == "browser" for s in view.steps), changed), daemon=True, name="chopper-form-run").start()
    return {"ok": True}


def stop(slug: str) -> None:
    """Each run ends before its next step."""
    with _LOCK:
        proc, state = _PROCS.get(slug), _STATE.get(slug) or {}
        if state.get("state") == "running":
            _STATE[slug] = {**state, "state": "stopping"}
            if proc is not None:
                _tell(proc)


def _tell(proc: subprocess.Popen) -> None:
    try:
        proc.stdin.write("stop\n")
        proc.stdin.flush()
    except OSError:
        pass  # it has just ended


def _run(slug: str, rows: list[dict[str, str]], browser: bool, changed: Callable[[], None]) -> None:
    began, end = time.monotonic(), {}
    try:
        browser and surface.ensure_shared()  # the app owns the shared browser, so the windows outlive this run's process
    except Exception:
        pass  # the process launches it then
    try:
        env = {**os.environ, "CHOPPER_VIEWER_PORT": str(settings.PORT), "CHOPPER_REPAIR_HOLD_S": "0"}  # it ends, so it can hold nothing for a repair
        with open(LOGS_DIR / "form_runs.log", "ab") as log:
            proc = subprocess.Popen([sys.executable, "-m", "chopper.mcp.run_rows"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=log, text=True, encoding="utf-8", creationflags=NO_WINDOW)
            proc.stdin.write(json.dumps({"slug": slug, "rows": rows}) + "\n")
            proc.stdin.flush()
            with _LOCK:
                _PROCS[slug] = proc
                if _STATE[slug]["state"] == "stopping":  # asked while the browser was still opening
                    _tell(proc)
            told = proc.stdout.read().strip().splitlines()
            proc.wait()
        end = {"results": json.loads(told[-1])} if told else {"error": "it ended without a result; see logs/form_runs.log"}
    except (OSError, ValueError) as exc:
        end = {"error": str(exc)}
    finally:
        with _LOCK:
            _PROCS.pop(slug, None)
            _STATE[slug] = {"state": "done", "rows": len(rows), "seconds": round(time.monotonic() - began), **end}
        changed()
