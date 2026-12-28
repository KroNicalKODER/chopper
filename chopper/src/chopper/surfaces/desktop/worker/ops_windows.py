from __future__ import annotations

import os
import time
from typing import Any

import win32api
import win32con
import win32gui
import win32process

from ....core.errors import Code
from ....core.result import EVIDENCE_UNPROVEN, EVIDENCE_VERIFIED, err, ok
from ..winapi import desktops, process

# Only Notepad has recorded end-to-end evidence on a named desktop.
VERIFIED_EXECUTABLES = {"notepad.exe"}

DISCOVERY_TIMEOUT = 30.0
DISCOVERY_INTERVAL = 0.1
GW_ENABLEDPOPUP = 6  # not in win32con
STILL_ACTIVE = 259
CLOSE_TIMEOUT = 5.0

# Windows this worker launched, so cleanup never touches anything else.
OWNED_HWNDS: set[int] = set()

# Kill-on-close Job Object holding every app this session launched; set by the
# worker at startup. Launched processes join it so they die when the worker exits.
_JOB = None


def set_job(job) -> None:
    global _JOB
    _JOB = job


# PIDs this session caused (launcher + window owners) and the PIDs that already
# existed when the worker started. Cleanup only ever terminates the difference,
# so a pre-existing shell/singleton (e.g. the user's explorer.exe) is never hit.
OWNED_PIDS: set[int] = set()
_PREEXISTING_PIDS: set[int] = set(win32process.EnumProcesses())

PROCESS_TERMINATE = 0x0001


def _terminate_session_pids() -> list[dict[str, Any]]:
    report = []
    alive = set(win32process.EnumProcesses())
    for pid in sorted(OWNED_PIDS):
        if pid in _PREEXISTING_PIDS or pid == os.getpid() or pid not in alive:
            continue
        ok_ = False
        try:
            handle = win32api.OpenProcess(PROCESS_TERMINATE, False, pid)
            win32api.TerminateProcess(handle, 1)
            win32api.CloseHandle(handle)
            ok_ = True
        except Exception:
            pass
        report.append({"pid": pid, "terminated": ok_})
    OWNED_PIDS.clear()
    return report


def _describe(hwnd: int) -> dict[str, Any] | None:
    try:
        _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
        return {
            "hwnd": int(hwnd),
            "pid": int(pid),
            "title": win32gui.GetWindowText(hwnd),
            "class": win32gui.GetClassName(hwnd),
            "visible": bool(win32gui.IsWindowVisible(hwnd)),
        }
    except Exception:
        return None


def _enumerate() -> list[dict[str, Any]]:
    """Top-level windows visible to this worker's desktop context."""
    found: list[dict[str, Any]] = []

    def callback(hwnd, _):
        item = _describe(hwnd)
        if item is not None:
            found.append(item)
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except win32gui.error:
        # An empty named desktop makes EnumWindows fail with a stale last-error
        # (seen: 2, 6, 123); with nothing enumerated that is an empty list.
        if found:
            raise
    return found


def list_windows(params: dict[str, Any]) -> dict[str, Any]:
    only_visible = params.get("only_visible", True)
    title_contains = (params.get("title_contains") or "").strip().lower()

    windows = _enumerate()
    if only_visible:
        windows = [w for w in windows if w["visible"]]
    if title_contains:
        windows = [w for w in windows if title_contains in w["title"].lower()]

    return ok(
        {
            "desktop": desktops.current_desktop_name(),
            "count": len(windows),
            "windows": windows,
        },
        resolved_by="enum_windows",
    )


def launch_app(params: dict[str, Any]) -> dict[str, Any]:
    argv = params.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return err(Code.WINDOW, "argv must be a non-empty list of strings")

    timeout = float(params.get("discovery_timeout", DISCOVERY_TIMEOUT))
    executable = argv[0].replace("/", "\\").rsplit("\\", 1)[-1].lower()
    level = EVIDENCE_VERIFIED if executable in VERIFIED_EXECUTABLES else EVIDENCE_UNPROVEN
    desktop = desktops.current_desktop_name()

    grace = float(params.get("handoff_grace_s", timeout))
    before = {w["hwnd"] for w in _enumerate()}
    started = time.time()
    process_handle, launcher_pid = process.launch(argv, desktop, params.get("cwd"), job=_JOB)

    discovered: list[dict[str, Any]] = []
    deadline, exited_at = started + timeout, None
    while time.time() < deadline:
        discovered = [
            w for w in _enumerate() if w["hwnd"] not in before and w["visible"] and w["title"]
        ]
        if discovered:
            break
        code = win32process.GetExitCodeProcess(process_handle)
        if code != STILL_ACTIVE:  # a launcher may hand off and exit (explorer.exe exits 1): wait a short grace only
            exited_at = exited_at or time.time()
            if time.time() - exited_at >= grace:
                if code != 0:
                    return err(Code.WINDOW, f"the app exited with code {code} before showing a window",
                               {"argv": argv, "exit_code": code, "launcher_pid": launcher_pid,
                                "stderr": "the session's worker_stderr.log in its artifacts folder"})
                break
        time.sleep(DISCOVERY_INTERVAL)

    OWNED_PIDS.add(launcher_pid)
    for window in discovered:
        OWNED_HWNDS.add(window["hwnd"])
        OWNED_PIDS.add(window["pid"])

    return ok(
        {
            "launcher_pid": launcher_pid,
            "process_handle": process_handle,
            "desktop": desktop,
            "windows": discovered,
            "window": discovered[0] if discovered else None,
            "discovery_timed_out": not discovered,
            "handed_off": exited_at is not None,  # the launcher exited 0: the app may have opened elsewhere
            "note": (
                "No new visible window appeared. Expected for silent installers and "
                "console tools; for packaged (UWP) apps it means the app is unsupported."
                if not discovered
                else ""
            ),
        },
        evidence_level=level,
        resolved_by="create_process_lpdesktop",
    )


def close_window(params: dict[str, Any]) -> dict[str, Any]:
    hwnd = params.get("hwnd")
    if not isinstance(hwnd, int):
        return err(Code.WINDOW, "hwnd must be an integer")
    if not win32gui.IsWindow(hwnd):
        OWNED_HWNDS.discard(hwnd)
        return ok({"hwnd": hwnd, "already_closed": True}, resolved_by="is_window")

    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    deadline = time.time() + float(params.get("timeout", CLOSE_TIMEOUT))
    while time.time() < deadline:
        if not win32gui.IsWindow(hwnd):
            OWNED_HWNDS.discard(hwnd)
            return ok({"hwnd": hwnd, "closed": True}, resolved_by="wm_close")
        if not win32gui.IsWindowEnabled(hwnd) and (asks := win32gui.GetWindow(hwnd, GW_ENABLEDPOPUP)):
            return err(Code.WINDOW, "the window asks something before it closes (unsaved work?): answer in question_hwnd",
                       {"hwnd": hwnd, "question_hwnd": asks, "title": win32gui.GetWindowText(asks)}, resolved_by="wm_close")
        time.sleep(DISCOVERY_INTERVAL)

    # Never terminate by PID: modern Notepad delegates windows to other processes.
    return err(
        Code.TIMEOUT,
        "window still open after WM_CLOSE; no process was terminated",
        {"hwnd": hwnd},
        resolved_by="wm_close",
    )


def close_owned_windows() -> dict[str, Any]:
    """Graceful WM_CLOSE on this session's windows, then terminate any of its
    own still-alive processes (delegated/windowless ones WM_CLOSE leaves behind).
    The kill-on-close job is the final backstop when the worker exits."""
    # WM_CLOSE to all at once and one shared wait: one at a time, several slow windows (Notepad restoring old tabs)
    # outlasted the controller's shutdown timeout and end_session reported a failed step although the worker finished.
    hwnds = sorted(h for h in OWNED_HWNDS if win32gui.IsWindow(h))
    for hwnd in hwnds:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    deadline = time.time() + CLOSE_TIMEOUT
    while time.time() < deadline and any(win32gui.IsWindow(h) for h in hwnds):
        time.sleep(DISCOVERY_INTERVAL)
    windows = [{"hwnd": h, "ok": not win32gui.IsWindow(h),
                "error": None if not win32gui.IsWindow(h) else
                {"code": Code.TIMEOUT, "message": "window still open after WM_CLOSE; no process was terminated"}}
               for h in hwnds]
    OWNED_HWNDS.clear()
    return {"windows": windows, "terminated": _terminate_session_pids()}
