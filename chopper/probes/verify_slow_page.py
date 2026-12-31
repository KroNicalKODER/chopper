"""A page whose text is there counts as opened when one of its pictures never comes (found on amazon.in, 2026-12-30: a replay stopped).

Local pages, headless: a picture that never comes, a page whose own text never comes, a link to the slow page, a quick page, a page that loads
itself again while Chopper looks at it (amazon.in, 2026-12-31: two of three runs side by side stopped at their first step).
Run: .\\.venv\\Scripts\\python.exe probes\\verify_slow_page.py   (cwd = chopper/)
"""
import http.server
import os
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_slow_page")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false",
                  CHOPPER_GUARD_ENABLED="false", CHOPPER_SCREENS_HANDOVER="false", CHOPPER_BROWSER_NAV_TIMEOUT_MS="8000", CHOPPER_BROWSER_SLOW_PARTS_MS="3000")
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS, GO = [], threading.Event()


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name} {info}", flush=True)


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/never":
            GO.wait(120)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>shop</title><p>Price 23,499</p><a href=/slow>To the offer</a>")
        self.wfile.flush()
        if self.path == "/half":
            GO.wait(120)
        if self.path == "/slow":
            self.wfile.write(b"<img src=/never>")

    def log_message(self, *a):
        pass


web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
threading.Thread(target=web.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{web.server_port}"


def timed(fn, *a, **k):
    t = time.monotonic()
    return fn(*a, **k), round(time.monotonic() - t, 1)


try:
    quick, took = timed(surface.navigate, f"{base}/quick")
    check("1 a quick page says nothing about loading", quick["ok"] and "still_loading" not in quick["data"], took)
    slow, took = timed(surface.navigate, f"{base}/slow")
    check("2 a page whose picture never comes is opened, and it is said", slow["ok"] and "still_loading" in slow["data"] and 3 <= took < 7, (took, slow["error"]))
    half, took = timed(surface.navigate, f"{base}/half")
    check("3 a page whose own text does not end is not opened", not half["ok"] and took >= 7, (took, (half["error"] or {}).get("message", "")[:60]))
    surface.navigate(f"{base}/quick")
    ref = surface.BrowserDiscovery().find_elements(surface.BrowserTarget(surface="browser"), ["To the offer"], 1)["data"]["results"][0]["matches"][0]["ref"]
    click, took = timed(surface.click, ref)
    check("4 a click that leads there comes back too", click["ok"] and click["data"]["url"].endswith("/slow") and took < 7, took)
    look, times = surface._block_marker, []

    def reloaded(page):  # the page loads itself again exactly while Chopper looks at it
        times.append(1)
        if len(times) <= 2:
            page.evaluate("() => { location.reload(); return new Promise(() => {}); }")
        return look(page)
    surface._block_marker = reloaded
    again, took = timed(surface.navigate, f"{base}/quick")
    surface._block_marker = look
    check("5 a page that loads itself again while it is looked at is looked at again", again["ok"] and len(times) == 3,
          (took, (again["error"] or {}).get("message", "")[:90]))
finally:
    GO.set()
    surface.shutdown()
print(f"\n{sum(CHECKS)}/{len(CHECKS)} checks passed", flush=True)
os._exit(0 if CHECKS and all(CHECKS) else 1)
