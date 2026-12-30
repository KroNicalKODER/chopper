"""A batch of replays leaves no pile of windows: a saved form's window closes, after the save has arrived; an unsent one stays and the app shows it.
Counted in Chrome itself, not in Chopper's own list. Run: .\\.venv\\Scripts\\python.exe probes\\verify_batch_windows.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_batch_windows")
(RUN / "logs").mkdir(parents=True)
PORT = 8857
os.environ.update(CHOPPER_VIEWER_LOCK="false", CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT),
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_GUARD_ENABLED="false", CHOPPER_BROWSER_MODE="chrome",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "chrome"))

from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS, SAVED = [], []
PAGE = b"""<!doctype html><title>Supplier</title><form onsubmit="return false"><label>Company <input id=c></label></form><p id=m></p>
<button type=button onclick="fetch('/save',{method:'POST',body:c.value}).then(r=>r.text()).then(()=>{c.value='';m.textContent='Saved'})">Save supplier</button>"""


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


class Handler(BaseHTTPRequestHandler):
    def _send(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(PAGE)

    def do_POST(self):
        text = self.rfile.read(int(self.headers["Content-Length"])).decode()
        time.sleep(1.5)  # longer than Chopper waits after a click
        self._send(b"ok")
        SAVED.append(text)

    def log_message(self, *a):
        pass


def pages():
    with urllib.request.urlopen(f"http://127.0.0.1:{surface._port_alive()}/json/list") as r:
        return [t["url"] for t in json.load(r) if t["type"] == "page" and t["url"].startswith("http://127")]


def shown():
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("GET", "/api/browser", headers={"X-Chopper": "1"})
    return json.loads(c.getresponse().read())["windows"]


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    s, target, app = build_server(), {"surface": "browser"}, None

    async def call(tool, **args):
        return json.loads((await s.call_tool(tool, args)).content[0].text)

    async def ref(word):
        found = await call("find_elements", target=target, keywords=[word])
        return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if set(m["actions"]) & {"type", "click"})

    try:
        for slug, save in (("saved", True), ("unsent", False)):
            await call("record_start", slug=slug, title="a supplier", params={"company": "Blue Harbor"})
            await call("browser_navigate", url=f"http://127.0.0.1:{srv.server_port}/")
            await call("browser_type", ref=await ref("Company"), text="Blue Harbor")
            if save:
                await call("browser_click", ref=await ref("Save supplier"))
            await call("record_stop")
        await asyncio.sleep(2)
        before = len(pages())
        SAVED.clear()
        out = await call("replay_many", runs=[{"slug": "saved", "params": {"company": f"Firm {i}"}} for i in range(8)])
        await asyncio.sleep(1)
        check(f"8 forms saved without AI, each arrived once ({len(SAVED)})", out["ok"] and out["data"]["all_ok"]
              and sorted(SAVED) == [f"Firm {i}" for i in range(8)])
        check(f"Chrome has no window more than before ({len(pages())}, before {before})", len(pages()) == before)

        key, held = "1_x", surface.LOGS_DIR / "browser_1_x.jpg"
        surface._WINDOWS["x"] = w = surface._Window("x")
        w.key = key
        held.write_bytes(b"picture")
        reader = open(held, "rb")  # as the app does while it shows it
        threading.Timer(.3, reader.close).start()
        surface.close("x", handover=False)
        check("a closed window's picture is deleted also when the app was reading it", not held.exists())

        for i in range(20):  # what killed processes leave behind
            (RUN / "logs" / f"browser_999999_dead{i}.json").write_text(json.dumps(
                {"target_id": f"DEAD{i}", "pid": 999999, "name": f"dead{i}", "handed": True}), encoding="utf-8")
        out = await call("replay_many", runs=[{"slug": "unsent", "params": {"company": f"Firm {i}"}} for i in range(3)])
        await asyncio.sleep(1)
        check(f"3 filled forms nobody sent stay open for the user ({len(pages()) - before})", out["data"]["all_ok"] and len(pages()) == before + 3)
        app, t = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(), stdout=subprocess.DEVNULL,
                                  stderr=open(RUN / "viewer_stderr.log", "w")), time.time()
        kept = []
        while time.time() - t < 30 and len(kept) < 3:
            await asyncio.sleep(.5)
            try:
                kept = [w for w in shown() if w["name"].startswith("kept-")]
            except OSError:
                pass
        check(f"the app shows all 3, also behind 20 records of windows long gone ({time.time() - t:.1f} s)", len(kept) == 3)
    finally:
        if app:
            app.kill()
        surface.shutdown()
        srv.shutdown()
    print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return len(CHECKS) == 5 and all(CHECKS)


if __name__ == "__main__":
    good = asyncio.run(main())
    sys.stdout.flush()
    os._exit(0 if good else 1)
