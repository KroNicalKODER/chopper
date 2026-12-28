"""Apps that escape a hidden desktop (B21): Windows starts Store apps itself (sihost, the activation service), in the
user's session, ignoring the desktop Chopper asked for. Only a process on the user's desktop can read those windows
(handles from a hidden desktop read back empty), so the controller snapshots before a launch and checks after it."""
from __future__ import annotations

import time
from typing import Any

import psutil
import win32con
import win32gui
import win32process

from . import desktops

_ACTIVATION_HOSTS = {"sihost.exe", "svchost.exe", "applicationframehost.exe", "runtimebroker.exe"}


def snapshot() -> set[int]:
    return desktops.desktop_windows(desktops.DEFAULT_DESKTOP)


def _hosted_pid(frame: int) -> int | None:
    """A Store app's frame belongs to ApplicationFrameHost; the app itself owns the CoreWindow inside it."""
    found: list[int] = []

    def cb(hwnd, _):
        if win32gui.GetClassName(hwnd) == "Windows.UI.Core.CoreWindow":
            found.append(win32process.GetWindowThreadProcessId(hwnd)[1])
        return True
    try:
        win32gui.EnumChildWindows(frame, cb, None)
    except win32gui.error:
        pass
    return found[0] if found else None


def escaped(before: set[int], started: float, launcher_pid: int) -> list[dict[str, Any]]:
    """New windows on the user's desktop whose app started after the launch, from our launcher or Windows' app
    activation. They are ours, so they are closed. A window the user opens from Start/Explorer has another parent."""
    # shortcut: a Store app the user starts by other means within these seconds would count too; upgrade: match the package
    out = []
    for hwnd in snapshot() - before:
        try:
            if not (win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd)):
                continue
            cls = win32gui.GetClassName(hwnd)
            pid = _hosted_pid(hwnd) if cls == "ApplicationFrameWindow" else win32process.GetWindowThreadProcessId(hwnd)[1]
            proc = psutil.Process(pid) if pid else None
            parent = proc.parent() if proc else None
            if parent and proc.create_time() >= started - 1 and (
                    parent.pid == launcher_pid or parent.name().lower() in _ACTIVATION_HOSTS):
                out.append({"hwnd": hwnd, "title": win32gui.GetWindowText(hwnd), "class": cls, "process": proc.name()})
        except (win32gui.error, psutil.Error):
            continue
    for w in out:
        win32gui.PostMessage(w["hwnd"], win32con.WM_CLOSE, 0, 0)
    return out


def wait_escaped(before: set[int], started: float, launcher_pid: int, wait_s: float) -> list[dict[str, Any]]:
    deadline = time.time() + wait_s
    while True:
        found = escaped(before, started, launcher_pid)
        if found or time.time() >= deadline:
            return found
        time.sleep(0.25)
