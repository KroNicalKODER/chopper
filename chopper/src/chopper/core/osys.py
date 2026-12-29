"""What differs between Windows, macOS and Linux outside the desktop surface."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import psutil

WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # creationflags must be 0 elsewhere


def python_exe() -> str:
    """This Python, with a console (on Windows the app itself may run in pythonw.exe)."""
    return str(Path(sys.executable).with_name("python.exe")) if WINDOWS else sys.executable


def open_file(path: Path) -> None:
    """In the user's own program for it, on their screen."""
    if WINDOWS:
        os.startfile(path)
    else:
        subprocess.Popen(["open" if MAC else "xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def kill_tree(proc: subprocess.Popen) -> None:
    """The process and every program it started."""
    try:
        family = psutil.Process(proc.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        family = []
    proc.kill()
    for child in family:
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass


@contextmanager
def file_lock(path: Path, wait_s: float):
    """One process at a time; the others wait, at most wait_s."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait_s
    with open(path, "ab") as f:
        while True:
            try:
                _lock(f, True)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        try:
            yield
        finally:
            _lock(f, False)


def _lock(f, on: bool) -> None:
    if WINDOWS:
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK if on else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB if on else fcntl.LOCK_UN)
