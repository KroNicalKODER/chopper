"""Shared by probes: was a program's window ever the one in front? Looks every 10 ms (the person at the PC may switch their own)."""
import threading
import time

import psutil
import win32gui
import win32process


class FocusWatch:
    def __init__(self, marker: str) -> None:
        self.marker, self.seen, self.on = marker, 0, True  # marker: part of the program's command line

    def _run(self) -> None:
        while self.on:
            try:
                pid = win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1]
                self.seen += self.marker in " ".join(psutil.Process(pid).cmdline())
            except (psutil.Error, ValueError, win32gui.error):
                pass
            time.sleep(0.01)

    def __enter__(self) -> "FocusWatch":
        self.thread = threading.Thread(target=self._run)
        self.thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        time.sleep(1)
        self.on = False
        self.thread.join()
