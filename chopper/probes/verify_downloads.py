"""Downloads while several browser windows share one Chrome: every file whole and under its own name, also while other windows open
and close. Real minimized Chrome on a scratch profile, a local site, no AI.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_downloads.py   (cwd = chopper/)
"""
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_downloads")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_ARTIFACTS_DIR=str(RUN / "files"), CHOPPER_BROWSER_MODE="chrome", CHOPPER_BROWSER_HEADLESS="false",
                  CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "profile"), CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8865")

from chopper.core.discovery.contract import BrowserTarget  # noqa: E402
from chopper.core.paths import DOWNLOADS_DIR  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS, FIND = [], surface.BrowserDiscovery().find_elements


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


def content(n):
    return f"file {n} ".encode() * 5000


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        n = self.path.rsplit("/", 1)[-1]
        time.sleep(0.3)
        is_file = self.path.startswith("/file/")
        data = content(n) if is_file else f"<!doctype html><title>{n}</title><a href='/file/{n}'>Download PDF</a>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf" if is_file else "text/html")
        self.send_header("Content-Length", str(len(data)))
        if is_file:
            self.send_header("Content-Disposition", f'attachment; filename="{n}.pdf"')
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_port}"


def get(window, n):
    """Open the page of n in that window and press its link; what the tool said it saved."""
    out = surface.navigate(f"{BASE}/page/{n}", window=window, second_window_reason="check")
    if out["ok"]:
        found = FIND(BrowserTarget(surface="browser", window=window), ["Download PDF"], 1)
        out = surface.click(found["data"]["results"][0]["matches"][0]["ref"], window=window)
    return out["data"].get("downloads") or [] if out["ok"] else [str(out["error"])]


def good(n):
    p = DOWNLOADS_DIR / f"{n}.pdf"
    return p.is_file() and p.read_bytes() == content(n)


def job(i):
    """Like one replay: a window of its own that closes after it."""
    said = get(f"w{i}", f"job{i}")
    surface.close(f"w{i}")
    return said


def told(said, n):
    return any(x.endswith(f"{n}.pdf") for x in said)


try:
    said = get("main", "one")
    check("1 one window: the file is whole and the tool names it", good("one") and told(said, "one"), said)
    get("other", "two")
    said = get("main", "three")
    check("2 the first window still downloads after a second one opened", good("two") and good("three") and told(said, "three"), said)
    surface.close("other")
    said = get("main", "four")
    check("3 and after the second one closed", good("four") and told(said, "four"), said)
    with ThreadPoolExecutor(4) as pool:
        all_said = list(pool.map(job, range(16)))
    whole = [i for i in range(16) if good(f"job{i}")]
    named = [i for i in range(16) if told(all_said[i], f"job{i}")]
    check("4 16 windows, 4 at a time, each closing after its download: all files whole", len(whole) == 16,
          f"{len(whole)} whole, {len(named)} named by the tool")
    check("5 the tool named every file", len(named) == 16, [s for i, s in enumerate(all_said) if i not in named][:3])
    said = get("main", "last")
    check("6 the first window still downloads", good("last") and told(said, "last"), said)
finally:
    surface.shutdown()
    print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
sys.stdout.flush()
os._exit(0 if len(CHECKS) == 6 and all(CHECKS) else 1)
