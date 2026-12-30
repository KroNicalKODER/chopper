"""Waiting for something to happen instead of looking again and again: the system wakes the waiting thread when a file in a folder
changes or a process ends."""
from __future__ import annotations

import sys
import threading
import time
from functools import cache
from pathlib import Path
from typing import Callable

BROKEN_S = 0.5  # without the watcher (its folder was deleted): look this often after all


class Signal:
    """Counts changes. Read `n`, do the work, then wait(n): a change during the work is not missed."""

    def __init__(self) -> None:
        self.n, self.broken = 0, False
        self.call: Callable[[], None] | None = None  # told of every change, in the thread that made it: must be quick
        self._cond = threading.Condition()

    def bump(self) -> None:
        with self._cond:
            self.n += 1
            self._cond.notify_all()
        if self.call:
            self.call()

    def wait(self, seen: int, timeout: float) -> None:
        with self._cond:
            self._cond.wait_for(lambda: self.n != seen, timeout=max(0.0, min(timeout, BROKEN_S) if self.broken else timeout))


def watch(folder: Path, changed: Callable[[str | None], None], ready: threading.Event | None = None) -> None:
    """Call changed(relative path) for every file change below folder, None when some were missed. Blocks: own thread."""
    if sys.platform != "win32":
        return _watch_elsewhere(folder, changed, ready)
    import win32con
    import win32file

    folder.mkdir(parents=True, exist_ok=True)
    handle = win32file.CreateFile(str(folder), 0x0001, win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE
                                  | win32con.FILE_SHARE_DELETE, None, win32con.OPEN_EXISTING,
                                  win32con.FILE_FLAG_BACKUP_SEMANTICS, None)
    what = win32con.FILE_NOTIFY_CHANGE_FILE_NAME | win32con.FILE_NOTIFY_CHANGE_LAST_WRITE | win32con.FILE_NOTIFY_CHANGE_SIZE
    if ready:
        ready.set()
    while True:
        found = win32file.ReadDirectoryChangesW(handle, 64 * 1024, True, what, None, None)
        for name in {n for _, n in found} or {None}:
            changed(name.replace("\\", "/") if name else None)


def _watch_elsewhere(folder: Path, changed: Callable[[str | None], None], ready: threading.Event | None) -> None:
    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.observers import Observer

    folder.mkdir(parents=True, exist_ok=True)
    folder = folder.resolve()  # macOS reports real paths (/private/var for /var)

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event: FileSystemEvent) -> None:
            if event.is_directory or event.event_type not in ("created", "modified", "moved", "deleted"):
                return  # on Linux reading a file is an event too, and the reader would wake itself
            for p in filter(None, (event.src_path, event.dest_path)):
                changed(Path(p).relative_to(folder).as_posix() if Path(p).is_relative_to(folder) else None)

    observer = Observer()
    observer.schedule(Handler(), str(folder), recursive=True)
    observer.start()
    if ready:
        ready.set()
    observer.join()


@cache
def _signal(folder: Path) -> Signal:
    sig, ready = Signal(), threading.Event()

    def run() -> None:
        try:
            watch(folder, lambda _name: sig.bump(), ready)
        except Exception as exc:
            print(f"watching {folder.name} ended: {type(exc).__name__}: {exc}", file=sys.stderr)
        sig.broken = True
        ready.set()
        sig.bump()

    threading.Thread(target=run, daemon=True, name=f"chopper-watch-{folder.name}").start()
    ready.wait(5)
    return sig


_LOCK = threading.Lock()


def signal(folder: Path) -> Signal:
    """One watcher per folder and process."""
    with _LOCK:
        return _signal(folder)


_ENDING: dict[int, list[Callable[[], None]]] = {}


def when_ended(pid: int, call: Callable[[], None]) -> None:
    """call() once the process has ended (the system wakes the thread); the same call twice for one pid counts once."""
    import psutil

    with _LOCK:
        if pid in _ENDING:
            if call not in _ENDING[pid]:
                _ENDING[pid].append(call)
            return
        _ENDING[pid] = [call]

    def run() -> None:
        try:
            psutil.Process(pid).wait()
        except psutil.NoSuchProcess:
            pass
        except psutil.Error:
            with _LOCK:
                del _ENDING[pid]
            return  # not ours to wait for: the slow recheck finds out
        with _LOCK:
            calls = _ENDING.pop(pid)
        for c in calls:
            c()

    threading.Thread(target=run, daemon=True, name=f"chopper-ends-{pid}").start()


if __name__ == "__main__":  # self-check
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        s = signal(Path(d))
        seen, t = s.n, time.monotonic()
        threading.Timer(0.3, (Path(d) / "a.json").write_text, args=("x",)).start()
        s.wait(seen, 5)
        assert s.n != seen and time.monotonic() - t < 1.5
        seen, t = s.n, time.monotonic()
        s.wait(seen - 1, 5)  # a change that came before the wait
        assert time.monotonic() - t < 0.2
        gone, too = threading.Event(), threading.Event()
        pid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"]).pid
        when_ended(pid, gone.set)
        when_ended(pid, too.set)
        assert gone.wait(10) and too.wait(1)
    print("ok")
