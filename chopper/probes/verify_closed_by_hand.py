"""Browser windows the user closes with Chrome's own x leave the Chopper app's list at once, also windows of finished
jobs and all of Chrome at once (before: "too busy" for 2 minutes, again each time the user came back to the app).
And a page that loads slowly keeps its live picture (before: "busy" until its last image was there).
Real minimized Google Chrome on a scratch profile. Run: .\\.venv\\Scripts\\python.exe probes\\verify_closed_by_hand.py   (cwd = chopper/)
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_closed_by_hand")
(RUN / "logs").mkdir(parents=True)
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_MODE="chrome",
                  CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "profile"), CHOPPER_SCREENS_HANDOVER="true",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8841")

import win32con  # noqa: E402
import win32gui  # noqa: E402
import win32process  # noqa: E402

from chopper.surfaces.browser import surface  # noqa: E402
from chopper.viewer import server  # noqa: E402

CHECKS = []


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/image":
            time.sleep(9)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<title>probe-{self.path[1:]}</title><p>page {self.path}</p>{'<img src=/image>' if self.path == '/slow' else ''}".encode())

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


def close_by_hand(title=""):
    """The x of this run's own Chrome windows, by process and page title."""
    pids, found = {p.pid for p in surface._profile_procs()}, []

    def each(h, _):
        if (win32gui.IsWindowVisible(h) and win32process.GetWindowThreadProcessId(h)[1] in pids
                and win32gui.GetClassName(h) == "Chrome_WidgetWin_1" and title in win32gui.GetWindowText(h)):
            found.append(h)
    win32gui.EnumWindows(each, None)
    for h in found:
        win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
    return len(found)


def listed():
    return sorted(w["name"] for w in server._browser_windows())


def until(cond, timeout=12.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return time.monotonic() - t0
        time.sleep(0.1)
    return None


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base, stop = f"http://127.0.0.1:{srv.server_port}", threading.Event()

    def look():  # someone has the app in front of them
        while not stop.wait(1):
            server._watching()
    server._watching()
    threading.Thread(target=look, daemon=True).start()
    try:
        opened = [surface.navigate(f"{base}/{n}", n)["ok"] for n in ("a", "b", "c", "d")]
        check("four windows are listed", all(opened) and until(lambda: listed() == ["a", "b", "c", "d"]) is not None)
        n, gone = close_by_hand("probe-a"), until(lambda: "a" not in listed())
        check(f"a window closed by hand leaves the list ({n} closed, after {gone and round(gone, 1)} s), the others stay",
              n == 1 and gone is not None and listed() == ["b", "c", "d"])
        check("nothing of it stays on disk", not list((RUN / "logs").glob(f"browser_{os.getpid()}_a.*")))
        again = surface.navigate(f"{base}/a", "a")
        time.sleep(3)
        check("opened again under the same name it is listed and stays", again["ok"] and "a" in listed())

        surface.close("b")  # a finished job's window, taken over by the app
        kept = surface.adopt(f"{os.getpid()}_b")
        until(lambda: kept in listed())
        n, gone = close_by_hand("probe-b"), until(lambda: kept not in listed())
        check(f"a finished job's window closed by hand leaves the list too ({n} closed, after {gone and round(gone, 1)} s)",
              bool(kept) and n == 1 and gone is not None)

        surface.close_by_user(f"{os.getpid()}_d")
        check("the app's own x still works", until(lambda: "d" not in listed()) is not None)

        n, gone = close_by_hand(), until(lambda: not listed())
        check(f"all of Chrome closed by hand empties the list ({n} closed, after {gone and round(gone, 1)} s, left {listed()})",
              n >= 2 and gone is not None)
        time.sleep(3)
        server._watch_since = time.time()  # the user looks away and comes back
        check(f"coming back to the app brings none of them back ({listed()})", not listed())
        after = surface.navigate(f"{base}/c", "c")
        check("the agent can still open a window afterwards", after["ok"] and until(lambda: listed() == ["c"]) is not None)

        busy, done = [], threading.Event()

        def state():
            while not done.wait(0.2):
                busy.extend(w["busy"] for w in server._browser_windows() if w["name"] == "c")
        threading.Thread(target=state, daemon=True).start()
        t0 = time.monotonic()
        slow = surface.navigate(f"{base}/slow", "c")
        took = time.monotonic() - t0
        done.set()
        check(f"a page that takes {took:.0f} s to load is never shown as busy ({sum(busy)} of {len(busy)} looks)",
              slow["ok"] and took > 8 and busy and not any(busy))
    finally:
        stop.set()
        for name in list(surface._WINDOWS):
            surface.close(name, handover=False)
        surface.shutdown()
        srv.shutdown()
    check("no Chrome of this run is left", until(lambda: not surface._profile_procs()) is not None)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{sum(c for _, c in CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return all(c for _, c in CHECKS)


if __name__ == "__main__":
    ok = main()
    sys.stdout.flush()
    os._exit(0 if ok else 1)
