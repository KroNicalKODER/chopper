"""The Run form of the Chops view: a person runs a Chop with other values, without an agent. The app as a subprocess, its own page clicked,
a local site that keeps what arrives, no model. Run: .\\.venv\\Scripts\\python.exe probes\\verify_run_form.py   (cwd = chopper/)
"""
import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_run_form")
(RUN / "logs").mkdir(parents=True)
PORT = 8861
os.environ.update(CHOPPER_VIEWER_LOCK="false", CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_ARTIFACTS_DIR=str(RUN / "files"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_BROWSER_MODE="chromium", CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PROFILE_DIR=str(RUN / "profile"))
import psutil  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS, KEPT, SENT, SLOW = [], [], [], []
PAGE = b"""<!doctype html><title>Supplier</title><label>Company <input id=c></label><label>City <input id=t></label><p id=m></p>
<button type=button onclick="fetch('/keep',{method:'POST',body:c.value+'|'+t.value}).then(()=>{m.textContent='Kept'})">Keep supplier</button>
<button type=button onclick="fetch('/send',{method:'POST',body:c.value}).then(()=>{m.textContent='Sent'})">Send message</button>"""


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name} {info}", flush=True)


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/slow"):
            SLOW.append(self.path)
            time.sleep(2)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def do_POST(self):
        {"/keep": KEPT, "/send": SENT}[self.path].append(self.rfile.read(int(self.headers["Content-Length"])).decode())
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def api(path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", json.dumps(body).encode() if body is not None else None,
                                 {"X-Chopper": "1", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        return json.load(exc)


async def until(fn, s=60):
    end = time.time() + s
    while time.time() < end:
        if got := await asyncio.to_thread(fn):
            return got
        await asyncio.sleep(.2)
    return None


def now(slug):
    return next(c for c in api("/api/chops")["chops"] if c["slug"] == slug)["run"]["now"] or {}


def over(slug):
    return (n := now(slug)).get("state") == "done" and n


async def record(base):
    s = build_server()

    async def call(tool, **a):
        return json.loads((await s.call_tool(tool, a)).content[0].text)

    async def ref(word, act):
        found = await call("find_elements", target={"surface": "browser"}, keywords=[word])
        return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if act in m["actions"])
    await call("record_start", slug="keep", title="keeps a supplier", params={"company": "Blue Harbor", "home_city": "Lisbon"})
    await call("browser_navigate", url=base)
    await call("browser_type", ref=await ref("Company", "type"), text="Blue Harbor")
    await call("browser_type", ref=await ref("City", "type"), text="Lisbon")
    await call("browser_click", ref=await ref("Keep supplier", "click"))
    await call("record_stop")
    await call("record_start", slug="slow", title="opens slow pages")
    for i in range(4):
        await call("browser_navigate", url=f"{base}slow{i}")
    await call("record_stop")
    os.environ["CHOPPER_GUARD_ENABLED"] = "false"
    from chopper.core import settings
    settings.guard_settings.cache_clear() if hasattr(settings.guard_settings, "cache_clear") else None
    await call("record_start", slug="send", title="sends a message", params={"company": "Blue Harbor"})
    await call("browser_navigate", url=base)
    await call("browser_type", ref=await ref("Company", "type"), text="Blue Harbor")
    print("recorded send:", (await call("browser_click", ref=await ref("Send message", "click")))["ok"])
    await call("record_stop")
    os.environ.pop("CHOPPER_GUARD_ENABLED")
    surface.shutdown()


async def main():
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    await record(f"http://127.0.0.1:{site.server_port}/")
    KEPT.clear(), SENT.clear(), SLOW.clear()
    try:
        api("/api/chops")
        raise SystemExit(f"port {PORT} is taken: an app of an earlier run is still open")
    except OSError:
        pass
    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], stdout=subprocess.DEVNULL, stderr=open(RUN / "app.log", "w"))
    try:
        def up():
            try:
                return api("/api/chops")
            except OSError:
                return None
        await until(up)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.click("#nav-chops")
            await page.click("button[aria-label='Run keep']")
            form = page.locator(".runform")
            await form.wait_for()
            labels = await form.locator("label b").all_inner_texts()
            await form.get_by_label("company").fill("Ann Works")
            await form.locator("button[type=submit]").click()
            await form.get_by_text("fill in home city").wait_for(timeout=5000)
            check("1 a box per input, in the order used; an empty one starts nothing and what was typed stays",
                  labels == ["company", "home city"] and await form.get_by_label("company").input_value() == "Ann Works" and not now("keep"), labels)
            await form.get_by_label("home city").fill("Oslo")
            await page.screenshot(path=RUN / "form.png")
            await form.locator("button[type=submit]").click()
            await page.locator(".runnow", has_text="Running").wait_for(timeout=5000)
            again = await asyncio.to_thread(api, "/api/chops/run", {"slug": "keep", "rows": [{"company": "x", "home_city": "y"}]})
            one = await until(lambda: over("keep"))
            check("2 it ran with the new values, once, and not twice at the same time", one and one["results"][0]["ok"] and KEPT == ["Ann Works|Oslo"] and "already running" in again.get("error", ""), (one, KEPT))
            KEPT.clear()
            await page.locator(".runnow", has_text="Completed").wait_for(timeout=5000)
            await page.click("button[aria-label='Run keep']")
            await page.evaluate("built.delete('chops')")
            rows = [("Bo Ltd", "Rome"), ("Cy Inc", "Bern"), ("Di GmbH", "Kiel")]
            for n, (company, city) in enumerate(rows):
                if n:
                    await form.get_by_text("Add row").click()
                part = form.locator("fieldset").nth(n)
                await part.get_by_label("company").fill(company)
                await part.get_by_label("home city").fill(city)
            await page.screenshot(path=RUN / "rows.png")
            await form.locator("button[type=submit]").click()
            many = await until(lambda: over("keep"))
            check("3 three rows, three runs with their own values", many and all(r["ok"] for r in many["results"]) and sorted(KEPT) == sorted("|".join(r) for r in rows), KEPT)
            await page.locator(".runnow", has_text="3 of 3 runs completed").wait_for(timeout=5000)
            await page.screenshot(path=RUN / "done.png")

            await page.click("button[aria-label='Run send']")
            await form.get_by_label("company").fill("Eve")
            waits = await form.get_by_text("waits for your OK").count()
            await form.locator("button[type=submit]").click()
            task = await until(lambda: next((t for t in api("/api/tasks")["tasks"] if t["kind"] == "approve"), None))
            before = list(SENT)
            await asyncio.to_thread(api, "/api/tasks/decide", {"id": task["id"], "decision": "approve"}) if task else None
            sent = await until(lambda: over("send"))
            check("4 what a Chop sends still waits for the user's Approve", waits == 1 and task and before == [] and SENT == ["Eve"] and sent["results"][0]["ok"], (before, SENT))

            await page.click('#nav-chops')
            await page.click("button[aria-label='Run slow']")
            await until(lambda: len(SLOW) >= 1)
            await page.locator(".runnow button", has_text="Stop").click()
            halted = await until(lambda: over("slow"))
            check("5 a Chop without inputs starts at once; Stop ends it before the next step", halted and not halted["results"][0]["ok"] and "stopped" in halted["results"][0]["text"] and len(SLOW) < 4, (halted, SLOW))
            wrong = [await asyncio.to_thread(api, "/api/chops/run", x) for x in ({"slug": "nope", "rows": [{}]}, {"slug": "keep"}, {"slug": "keep", "rows": [{"other": "1"}]}, {"slug": "slow", "rows": [{}] * 51})]
            check("6 wrong requests are refused with a reason", all("error" in w and not w.get("ok") for w in wrong), [w.get("error") for w in wrong])
            runs = [r for r in api("/api/runs")["runs"]]
            check("7 the runs are on the board, with 0 AI calls, and the page has no errors", len(runs) >= 6 and not any(r["ai_calls"] for r in runs) and errors == [], (len(runs), errors))
            await b.close()
    finally:
        for p in [*psutil.Process(app.pid).children(recursive=True), psutil.Process(app.pid)]:
            with contextlib.suppress(psutil.Error):
                p.kill()
        site.shutdown()
    print(f"\n{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}", flush=True)
    os._exit(0 if len(CHECKS) == 7 and all(CHECKS) else 1)


asyncio.run(main())
