"""The Chopper app on a slow computer: clicks are acknowledged at once and followed to their outcome, screens never sit black
without a word, a busy page's screen stays, half-typed answers and clicks are not lost.

The app as a subprocess on scratch DB and logs, a headless page through a proxy that answers slowly (each request holds its
connection for DELAY seconds, as a busy PC does); browser windows are played by frame and meta files, tasks made in process.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_app_feedback.py [old-index.html]   (cwd = chopper/; with a file: only measures it)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_app_feedback" + ("_old" if len(sys.argv) > 1 else ""))
(RUN / "logs" / "chats").mkdir(parents=True)
OLD = Path(sys.argv[1]).read_text(encoding="utf-8") if len(sys.argv) > 1 else None
PORT, SLOW, DELAY = (8813, 8814, 0.7) if OLD is None else (8815, 8816, 0.7)
os.environ["CHOPPER_VIEWER_DESKTOP_PREFIX"] = "ChopperProbe_"  # not the screens the user has open
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_DB=str(RUN / "chopper.db"),
                  CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_BROWSER_PERSISTENT="false",
                  CHOPPER_BROWSER_HEADLESS="true", CHOPPER_VAULT_DB=str(RUN / "vault.db"),
                  CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))
import psutil  # noqa: E402
from PIL import Image  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

from chopper.core import usertasks  # noqa: E402

LOGS = RUN / "logs"
KEY = f"{os.getpid()}_shop"
SCREEN = f"browser:{KEY}"
CHECKS: list[tuple[str, bool]] = []
DRAW = threading.Event()


class Proxy(BaseHTTPRequestHandler):
    delay = 0.0
    asked: list[str] = []

    def _pass_on(self):
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
        c.request("GET", self.path, headers={"Host": f"127.0.0.1:{PORT}"})
        r = c.getresponse()
        self.send_response(r.status)
        self.send_header("Content-Type", r.getheader("Content-Type"))
        self.end_headers()
        while data := r.read1():
            self.wfile.write(data)
            self.wfile.flush()

    def _go(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or None
        Proxy.asked.append(self.path.split("?")[0])
        time.sleep(Proxy.delay)
        if self.path.startswith("/api/events"):
            return self._pass_on()
        if OLD and self.path == "/":
            data, status, ctype = OLD.encode(), 200, "text/html"
        else:
            c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
            c.request(self.command, self.path, body, {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection")}
                      | {"Host": f"127.0.0.1:{PORT}"})
            r = c.getresponse()
            data, status, ctype = r.read(), r.status, r.getheader("Content-Type") or ""
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _go

    def log_message(self, *a):
        pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except OSError:
            self.close_connection = True


def check(name, cond, info=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


def painter():
    n = 0
    while True:
        if DRAW.is_set():
            n += 1
            tmp = LOGS / "frame.tmp"
            Image.new("RGB", (800, 450), (0, 120 + n % 60, 60)).save(tmp, "JPEG")
            try:
                os.replace(tmp, LOGS / f"browser_{KEY}.jpg")
            except OSError:
                pass  # being read
        time.sleep(1)


def ask(kind="approve", reason="press Place order", seconds=0.0, ok=True, screen=SCREEN):
    def run(_t):
        time.sleep(seconds)
        return {"ok": ok} if ok else {"ok": False, "error": {"message": "the button was gone"}}
    return usertasks.create(kind, screen, reason, {"approve": run, "reject": lambda t: {"ok": True}}, window="shop").id


async def until(fn, timeout=25.0):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if await fn():
            return time.monotonic() - t
        await asyncio.sleep(0.05)
    return None


async def main():
    (LOGS / "chats" / "c2.jsonl").write_text(json.dumps({"n": 0, "kind": "user", "text": "an older question", "data": {}}) + "\n")
    meta = LOGS / f"browser_{KEY}.json"
    meta.write_text(json.dumps({"pid": os.getpid(), "name": "shop"}))
    threading.Thread(target=painter, daemon=True).start()
    proxy = ThreadingHTTPServer(("127.0.0.1", SLOW), Proxy)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(), stdout=subprocess.DEVNULL,
                           stderr=open(RUN / "viewer_stderr.log", "w"))
    try:
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1400, "height": 900})
            for _ in range(80):
                try:
                    if (await page.goto(f"http://127.0.0.1:{PORT}/")).ok:
                        break
                except Exception:
                    await asyncio.sleep(0.5)
            Proxy.delay = DELAY
            if OLD is not None:
                DRAW.set()
            await page.goto(f"http://127.0.0.1:{SLOW}/", wait_until="commit")
            pic = "() => (document.querySelector('.card .screen img')||{}).naturalWidth > 0"
            if OLD is None:
                wait = page.locator(".card .wait")
                await wait.wait_for(timeout=20000)
                check("1 before the first picture the screen says what it does", "Opening the page" in await wait.inner_text())
                await page.screenshot(path=str(RUN / "opening.png"))
                DRAW.set()
            took = await until(lambda: page.evaluate(pic), 30)
            await asyncio.sleep(6)
            tid = ask()
            approve = page.locator(f'.task[data-id="{tid}"]').get_by_role("button", name="Approve")
            await approve.wait_for(timeout=40000)
            t = time.monotonic()
            await approve.click()
            if OLD is not None:
                async def acted():
                    return usertasks.get(tid).state == "approved"
                acted_s = await until(acted, 60)
                print(f"OLD PAGE: first picture after {took and round(took, 1)} s, click acted on after {acted_s and round(acted_s, 1)} s")
                return
            seen = await until(page.locator(f'.task[data-id="{tid}"] .st.wait').is_visible, 5)
            shown_s = time.monotonic() - t
            acted_s = await until(lambda: asyncio.to_thread(lambda: usertasks.get(tid).state == "approved"), 60)
            check("2 slow computer: the picture comes", took is not None, f"{took and round(took, 1)} s")
            check("3 a click is acknowledged at once", seen is not None and shown_s < 1.0, f"{shown_s:.2f} s")
            check("4 and acted on soon", acted_s is not None and acted_s < 6, f"{acted_s and round(acted_s, 1)} s")
            good = page.locator(".toast.good", has_text="Approved and done")
            await good.wait_for(timeout=15000)
            await page.screenshot(path=str(RUN / "outcome.png"))
            check("5 the outcome is said", True)

            Proxy.delay = 0.05
            await asyncio.sleep(2)
            Proxy.asked.clear()
            await asyncio.sleep(10)
            drawing = list(Proxy.asked)
            check("14 the page asks for nothing but new pictures", set(drawing) == {"/browser.jpg"} and len(drawing) <= 11, f"10 s: {len(drawing)}")
            tid = ask(reason="install the tool", seconds=3)
            card = page.locator(f'.task[data-id="{tid}"]')
            await card.get_by_role("button", name="Approve").click()
            await card.get_by_text("Chopper is doing it now").wait_for(timeout=10000)
            await page.screenshot(path=str(RUN / "processing.png"))
            check("6 a long action shows it is running, without buttons", await card.get_by_role("button").count() == 0)
            tid = ask(ok=False)
            await page.locator(f'.task[data-id="{tid}"]').get_by_role("button", name="Approve").click()
            await page.locator(".toast.bad", has_text="the button was gone").wait_for(timeout=15000)
            check("7 a failure is said, with its reason", True)

            q = ask("question", "Which size?")
            box = page.locator(f'.task[data-id="{q}"] textarea')
            await box.click()
            await box.type("medium")
            other = ask()
            await page.locator(f'.task[data-id="{other}"]').wait_for(timeout=10000)
            check("8 a half-typed answer survives a new task", await box.input_value() == "medium"
                  and await box.evaluate("e => e === document.activeElement"))
            await page.locator(f'.task[data-id="{other}"]').get_by_role("button", name="Reject").click()

            DRAW.clear()
            busy = page.locator(".card .wait.over", has_text="The page is busy")
            await busy.wait_for(timeout=20000)
            await page.screenshot(path=str(RUN / "busy.png"))
            check("9 a busy page keeps its screen and last picture", await page.evaluate(pic) and await page.locator(".card").count() == 1)

            Proxy.asked.clear()
            cpu = psutil.Process(app.pid).children(recursive=True) + [psutil.Process(app.pid)]
            before = sum(sum(p.cpu_times()[:2]) for p in cpu)
            await asyncio.sleep(8)
            used = sum(sum(p.cpu_times()[:2]) for p in cpu) - before
            check("15 nothing changes, nothing is asked", not Proxy.asked, f"8 s: {len(Proxy.asked)} requests, app CPU {100 * used / 8:.1f}% of a core")
            tab = page.locator("#chattabs .tab .x")
            check("10 an older chat says so and how to remove it", "earlier session" in await page.locator("#chatlog").inner_text())
            spot = await tab.first.bounding_box()
            await page.mouse.move(spot["x"] + 8, spot["y"] + 8)
            await page.mouse.down()
            await asyncio.sleep(2.2)  # longer than the tab list's poll
            await page.mouse.up()
            check("11 a slow press on x still closes the chat", await until(
                lambda: asyncio.to_thread(lambda: not (LOGS / "chats" / "c2.jsonl").exists()), 8) is not None)

            meta.write_text(json.dumps({"pid": os.getpid(), "name": "shop", "closed_by_user": True}))
            check("12 a closed window's screen goes", await until(lambda: page.evaluate("() => !document.querySelector('.card')"), 8) is not None)
            app.terminate()
            app.wait(10)
            Proxy.delay = 0
            proxy.shutdown()
            proxy.server_close()
            await page.locator("#offline").wait_for(state="visible", timeout=30000)
            await page.screenshot(path=str(RUN / "offline.png"))
            check("13 the page says when Chopper is not running", True)
            await b.close()
    finally:
        app.terminate()
    print(f"{sum(ok for _, ok in CHECKS)}/{len(CHECKS)} artifacts: {RUN}")
    sys.exit(0 if len(CHECKS) == 15 and all(ok for _, ok in CHECKS) else 1)


asyncio.run(main())
