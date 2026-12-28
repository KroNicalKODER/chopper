"""A click in a minimized window is quick, and still waits when the element is not ready.

    python probes/verify_quick_click.py
"""
import os
import statistics
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / f"{datetime.now():%Y%m%d_%H%M%S}_verify_quick_click"
(RUN / "logs").mkdir(parents=True)
os.environ.update(CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_BROWSER_MODE="chrome",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "profile"), CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8849",
                  CHOPPER_VIEWER_LOCK="false")

from chopper.core.discovery.contract import BrowserTarget  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

PAGE = b"""<!doctype html><title>clicks</title><style>.cover{position:fixed;inset:0;background:#8888}
@keyframes m{from{margin-left:0}to{margin-left:200px}} .moves{animation:m 1.5s linear}</style>
<button onclick="hit('plain')">Plain</button> <label><input type=checkbox onchange="hit('box')">Tick me</label>
<button id=late disabled onclick="hit('late')">Late</button>
<button onclick="hit('covered')">Covered</button>
<button id=mover onclick="hit('mover')">Mover</button>
<div style="height:3000px"></div><button onclick="hit('far')">Far down</button><p id=n></p>
<script>const hits=[];function hit(x){hits.push(x);n.textContent=hits.join(' ')}
function cover(ms){const d=document.createElement('div');d.className='cover';d.onclick=()=>hit('COVER');document.body.append(d);setTimeout(()=>d.remove(),ms)}</script>"""


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *_):
        pass


results = []


def check(name, good, detail=""):
    results.append(bool(good))
    print(f"{'PASS' if good else 'FAIL'}  {name}  {detail}", flush=True)


def js(code):
    return surface._run("w", lambda w: {"value": w.page.evaluate(code)})["value"]


def ref(name, role="button"):
    found = surface.BrowserDiscovery().find_elements(BrowserTarget(surface="browser", window="w"), [name], 1)
    return next(m["ref"] for m in found["data"]["results"][0]["matches"] if role in str(m))


def press(name, prepare=None, act=surface.click):
    r = ref(name, "checkbox" if act is not surface.click else "button")
    if prepare:
        js(prepare)
    t0 = time.perf_counter()
    out = act(r, window="w") if act is surface.click else act(r, True, window="w")
    return out, time.perf_counter() - t0


def hits():
    return js("hits.join(' ')").split()


site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=site.serve_forever, daemon=True).start()
try:
    surface.navigate(f"http://127.0.0.1:{site.server_port}/", "w")
    times = [press("Plain")[1] for _ in range(6)]
    check("1 six clicks in a minimized window, each under a second", max(times) < 1 and hits() == ["plain"] * 6,
          f"median {statistics.median(times) * 1000:.0f} ms")
    out, took = press("Tick me", act=surface.check)
    check("2 a checkbox is ticked as quickly", out["ok"] and took < 1 and hits()[-1] == "box", f"{took * 1000:.0f} ms")
    out, took = press("Far down")
    check("3 a button far down the page is scrolled to and clicked", out["ok"] and hits()[-1] == "far", f"{took * 1000:.0f} ms")
    out = surface.click(ref("Late"), window="w")
    check("4 a disabled button is refused, not clicked", not out["ok"] and "late" not in hits(), (out["error"] or {}).get("message", ""))
    out, took = press("Covered", "cover(1500)")
    check("5 a covered button is waited for, the cover is not clicked", out["ok"] and hits()[-1] == "covered"
          and "COVER" not in hits(), f"{took:.1f} s")
    out, took = press("Mover", "mover.className = 'moves'")
    check("6 a moving button is hit", out["ok"] and hits()[-1] == "mover", f"{took:.1f} s")
finally:
    surface.shutdown()
print(f"{sum(results)}/{len(results)}  {RUN}")
sys.stdout.flush()
os._exit(0 if len(results) == 6 and all(results) else 1)
