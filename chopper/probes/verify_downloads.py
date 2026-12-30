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
from chopper.surfaces.browser import documents, surface  # noqa: E402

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
        shown = self.path.startswith("/view/")  # a PDF the site means to be looked at
        is_file = self.path.startswith("/file/")
        links = "<a href=/view/shown1.pdf>Form one</a> <a target=_blank href=/view/shown2.pdf>Form two</a>" \
                " <a target=_blank href=/view/slow1.pdf>Slow new tab</a> <a href=/view/slow2.pdf>Slow same tab</a>"
        data = content(n.removesuffix(".pdf")) if shown else links.encode() if n == "shown" else content(n) if is_file else f"<!doctype html><title>{n}</title><a href='/file/{n}'>Download PDF</a>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf" if is_file or shown else "text/html")
        self.send_header("Content-Length", str(len(data)))
        if is_file:
            self.send_header("Content-Disposition", f'attachment; filename="{n}.pdf"')
        self.end_headers()
        self.wfile.write(data[:100])
        time.sleep(1.5 if n.startswith("slow") else 0)
        self.wfile.write(data[100:])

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
    surface.navigate(f"{BASE}/shown", window="main", second_window_reason="check")
    found = FIND(BrowserTarget(surface="browser", window="main"), ["Form one", "Form two"], 1)["data"]["results"]
    said = [surface.click(r["matches"][0]["ref"], window="main")["data"].get("downloads") or [] for r in found]
    check("7 a PDF Chrome would only show arrives as a file, from a link in the same tab and in a new one",
          all(good(n) and told(sum(said, []), n) for n in ("shown1", "shown2")), said)
    out = surface.navigate(f"{BASE}/view/shown3.pdf", window="main")
    check("8 and when its address is opened", out["ok"] and good("shown3") and told(out["data"].get("downloads") or [], "shown3"), out["data"] or out["error"])
    (DOWNLOADS_DIR / "note.txt").write_text("page one", encoding="utf-8")
    read, up = documents.read_document("note.txt")[0], surface.upload("e1", str(DOWNLOADS_DIR / "note.txt"), window="main")
    check("9 a downloaded file can be read, not uploaded", read["ok"] and "page one" in read["data"]["text"] and up["error"]["code"] == "POLICY", up["error"])
    real, tries = surface._watch, []

    def breaks_once(w, page):
        tries.append(w.name)
        if len(tries) == 1:
            page.close()
        real(w, page)
    surface._watch = breaks_once
    said = get("fresh", "again")
    surface._watch = real
    check("10 a window that is gone while it opens is opened once more", good("again") and tries[:2] == ["fresh", "fresh"], said)
    surface.navigate(f"{BASE}/shown", window="main", second_window_reason="check")
    found = FIND(BrowserTarget(surface="browser", window="main"), ["Slow new tab", "Slow same tab"], 1)["data"]["results"]
    slow = [surface.click(r["matches"][0]["ref"], window="main")["data"] or {} for r in found]
    check("11 a file that takes its time is named by its own click, and no empty tab stays",
          all(good(n) and told(d.get("downloads") or [], n) and d["url"].endswith("/shown") for n, d in zip(("slow1", "slow2"), slow)), slow)
finally:
    surface.shutdown()
    print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
sys.stdout.flush()
os._exit(0 if len(CHECKS) == 11 and all(CHECKS) else 1)
