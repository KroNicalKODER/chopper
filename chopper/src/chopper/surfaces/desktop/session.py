"""Desktop session lifecycle: named desktop + worker process.

isolated=True (default) creates a Win32 named desktop and holds its handle for
the worker's lifetime. isolated=False runs the worker on the active Default
desktop: no isolation, used only when a target app cannot run on a named
desktop. A named desktop is not a security boundary either way.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import win32api
import win32event

from ...core.errors import ChopperError, Code
from ...core.paths import LOGS_DIR, run_dir as make_run_dir
from ...core.settings import screens_settings
from .client import WorkerClient
from .protocol import ENV_EXPECTED_DESKTOP, ENV_HANDOVER, ENV_RUN_DIR, ENV_SESSION_ID, Op
from .winapi import desktops, process

WORKER_MODULE = "chopper.surfaces.desktop.worker"
WORKER_EXIT_TIMEOUT_MS = 10_000
HANDED_DIR = LOGS_DIR / "screens"  # <desktop>.json: screens handed to the user, shown as finished in the Chopper app


@dataclass
class Session:
    session_id: str
    isolated: bool
    desktop_name: str
    run_id: str
    run_dir: Path
    client: WorkerClient
    desktop_handle: int | None = None
    created_at: float = field(default_factory=time.time)

    def describe(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "isolated": self.isolated,
            "desktop": self.desktop_name,
            "worker_pid": (self.client.handshake or {}).get("pid"),
            "launcher_pid": self.client.pid,
            "run_id": self.run_id,
            "run_dir": str(self.run_dir),
            "physical_input": not self.isolated,
            "isolation_note": (
                "Win32 named desktop; an isolation convenience, not a security boundary."
                if self.isolated
                else "Running on the active Default desktop: no isolation."
            ),
        }


_SESSIONS: dict[str, Session] = {}
HANDED: list[str] = []  # desktops handed over since the last finish_job


def get(session_id: str) -> Session:
    session = _SESSIONS.get(session_id)
    if session is None:
        raise ChopperError(
            Code.SESSION, f"unknown session_id: {session_id!r}", known=list(_SESSIONS)
        )
    return session


def list_sessions() -> list[dict[str, Any]]:
    return [s.describe() for s in _SESSIONS.values()]


def _worker_env(desktop_name: str, run_dir: Path, session_id: str, isolated: bool) -> dict[str, str]:
    env = dict(os.environ)
    env[ENV_HANDOVER] = "1" if isolated and screens_settings().handover else "0"
    env[ENV_EXPECTED_DESKTOP] = desktop_name
    env[ENV_RUN_DIR] = str(run_dir)
    env[ENV_SESSION_ID] = session_id
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


def start_session(isolated: bool = True, desktop_name: str | None = None) -> Session:
    session_id = f"sess_{uuid.uuid4().hex[:12]}"
    run_id = f"{time.strftime('%Y%m%d_%H%M%S')}_{session_id}"
    run_path = make_run_dir(run_id)

    handle: int | None = None
    if isolated:
        desktop_name = desktop_name or f"Chopper_{session_id}"
        handle = desktops.create_desktop(desktop_name)
    else:
        desktop_name = desktops.DEFAULT_DESKTOP

    try:
        proc = process.launch_with_pipes(
            [sys.executable, "-m", WORKER_MODULE],
            desktop_name,
            run_path / "worker_stderr.log",
            cwd=str(run_path),
            env=_worker_env(desktop_name, run_path, session_id, isolated),
            detached=isolated and screens_settings().handover,
        )
    except Exception:
        desktops.close_desktop(handle)
        raise

    client = WorkerClient(proc)
    try:
        client.await_handshake()
    except Exception:
        client.close()
        _terminate(proc.process_handle)
        desktops.close_desktop(handle)
        raise

    session = Session(
        session_id=session_id,
        isolated=isolated,
        desktop_name=desktop_name,
        run_id=run_id,
        run_dir=run_path,
        client=client,
        desktop_handle=handle,
    )
    _SESSIONS[session_id] = session
    return session


def end_session(session_id: str) -> dict[str, Any]:
    """Each cleanup step is reported independently; one failure never hides another."""
    session = get(session_id)
    if session.isolated and screens_settings().handover:
        handed = _hand_over(session)
        if handed is not None:
            return handed
    steps: dict[str, Any] = {}

    shutdown = session.client.shutdown()
    steps["worker_shutdown"] = {
        "ok": bool(shutdown.get("ok")),
        "detail": shutdown.get("data") or shutdown.get("error"),
    }

    session.client.close()

    exited = win32event.WaitForSingleObject(
        session.client.process_handle, WORKER_EXIT_TIMEOUT_MS
    )
    steps["worker_exit"] = {
        "ok": exited == win32event.WAIT_OBJECT_0,
        "detail": f"WaitForSingleObject={exited}",
    }
    if exited != win32event.WAIT_OBJECT_0:
        steps["worker_terminate"] = {"ok": _terminate(session.client.process_handle)}
    else:
        _close_handle(session.client.process_handle)

    if session.isolated:
        closed = desktops.close_desktop(session.desktop_handle)
        steps["desktop_handle_closed"] = {"ok": closed, "detail": session.desktop_name}
    else:
        steps["desktop_handle_closed"] = {"ok": True, "detail": "no handle (Default desktop)"}

    _SESSIONS.pop(session_id, None)
    return {
        "session_id": session_id,
        "steps": steps,
        "all_ok": all(step.get("ok") for step in steps.values()),
        "run_dir": str(session.run_dir),
    }


def _hand_over(session: Session) -> dict[str, Any] | None:
    """The agent is done: the worker keeps the desktop and its apps until the user closes the screen in the Chopper app."""
    try:
        detached = session.client.call(Op.DETACH, {}, timeout=15.0)
    except ChopperError:  # worker already gone (the user closed the screen): normal cleanup
        return None
    session.client.close_input()  # the reader thread ends when the worker exits; closing its pipe now would block
    _close_handle(session.client.process_handle)
    desktops.close_desktop(session.desktop_handle)  # the worker's thread keeps the desktop alive
    _SESSIONS.pop(session.session_id, None)
    HANDED.append(session.desktop_name)
    HANDED_DIR.mkdir(parents=True, exist_ok=True)
    (HANDED_DIR / f"{session.desktop_name}.json").write_text(
        json.dumps({"session_id": session.session_id, "at": time.time()}), encoding="utf-8")
    return {
        "session_id": session.session_id,
        "handed_over": bool(detached.get("ok")),
        "detail": detached.get("data") or detached.get("error"),
        "note": "the screen stays open in the Chopper app until the user closes it; this session_id is no longer usable",
        "all_ok": bool(detached.get("ok")),
        "run_dir": str(session.run_dir),
    }


def end_all_sessions() -> list[dict[str, Any]]:
    out = []
    for session_id in list(_SESSIONS):
        try:
            out.append(end_session(session_id))
        except Exception as exc:
            out.append({"session_id": session_id, "error": f"{type(exc).__name__}: {exc}"})
    return out


def _terminate(process_handle: int) -> bool:
    try:
        win32api.TerminateProcess(process_handle, 1)
        return True
    except Exception:
        return False
    finally:
        _close_handle(process_handle)


def _close_handle(process_handle: int) -> None:
    try:
        win32api.CloseHandle(process_handle)
    except Exception:
        pass
