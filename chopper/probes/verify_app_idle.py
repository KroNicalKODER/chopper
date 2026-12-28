"""The Chopper app costs little while nothing happens or nobody looks, and misses nothing (no model, stub agent).

A request that arrives before its screen moves under the screen once that shows up. Browser windows draw pictures only while
the page is in front of someone; screens stay listed meanwhile and the picture is fresh again on return. A hidden desktop on
which nothing moves sends no new pictures, and a change still shows. Six processes may open a new database at once.
Prints the CPU used in each state. Run: .\\.venv\\Scripts\\python.exe probes\\verify_app_idle.py   (cwd = chopper/)
"""
import asyncio
import functools
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_app_idle")
(RUN / "web").mkdir(parents=True)
PORT = "8807"
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_VAULT_DB=str(RUN / "vault.db"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=PORT,
                  CHOPPER_BROWSER_MODE="chromium", CHOPPER_BROWSER_PROFILE_DIR=str(RUN / "profile"),
                  CHOPPER_VIEWER_PUSH_BEAT_S="3", CHOPPER_VIEWER_IDLE_STOP_S="5", CHOPPER_GUARD_ENABLED="false",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_REDACT_LAYERS="light")
from playwright.async_api import async_playwright  # noqa: E402

from chopper.core import usertasks  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond, note=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}{f' ({note})' if note else ''}", flush=True)


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    if not out["ok"]:
        print("==", name, json.dumps(out["error"])[:300])
    return out


def cpu(procs):
    return sum(sum(p.cpu_times()[:2]) for p in procs if p.is_running())


async def used(root, seconds, match):
    """Percent of one core used by root's processes whose command line matches."""
    procs = [p for p in [root, *root.children(recursive=True)] if match(" ".join(p.cmdline()))]
    before = cpu(procs)
    await asyncio.sleep(seconds)
    return 100 * (cpu(procs) - before) / seconds


def open_together():
    go = time.time() + 5
    code = (f"import time\nfrom chopper.db.store import SqliteChopStore\ntime.sleep(max(0, {go} - time.time()))\n"
            "SqliteChopStore().recent_runs(1)")
    env = {**os.environ, "CHOPPER_DB": str(RUN / "race.db")}
    procs = [subprocess.Popen([sys.executable, "-c", code], env=env, stderr=subprocess.DEVNULL) for _ in range(6)]
    return [p.wait(60) for p in procs]


async def main():
    codes = await asyncio.to_thread(open_together)
    check("1 six processes open a new database at once", codes == [0] * 6, codes)

    (RUN / "web" / "clock.html").write_text("<h1 id=t style='font-size:90px'>0</h1><script>setInterval(()=>{t.textContent=Date.now()},200)</script>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(RUN / "web"))
    handler.func.log_message = lambda *a: None
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(), stdout=subprocess.DEVNULL,
                           stderr=open(RUN / "viewer_stderr.log", "w"))
    captures = lambda: [p for p in psutil.Process(app.pid).children(recursive=True)  # noqa: E731
                        if "viewer.capture" in " ".join(p.cmdline())]
    s, me, sid = build_server(), psutil.Process(), None
    try:
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            for _ in range(60):
                try:
                    await page.goto(f"http://127.0.0.1:{PORT}/")
                    break
                except Exception:
                    await asyncio.sleep(0.5)
            await page.wait_for_function("told.readyState===1")

            key = f"{os.getpid()}_early"
            task = usertasks.create("login", f"browser:{key}", "log in first", {}, window="early")
            tid = task.id if hasattr(task, "id") else task
            card = page.locator(f'.task[data-id="{tid}"]')
            await card.wait_for(state="attached", timeout=8000)
            before = await page.locator(f'#otherlist .task[data-id="{tid}"]').count()
            surface._write_meta(key, target_id="none", pid=os.getpid(), name="early")
            under = page.locator(f'#grid .card .task[data-id="{tid}"]')
            try:
                await under.wait_for(state="visible", timeout=8000)
                moved = True
            except Exception:
                moved = False
            check("2 a request that came before its screen moves under it", before == 1 and moved)
            surface.meta_file(key).unlink()
            usertasks.update(tid, state="expired")

            await call(s, "browser_navigate", url=f"http://127.0.0.1:{web.server_port}/clock.html", window="w")
            frame = surface.frame_file(surface._WINDOWS["w"].key)
            digest = lambda: hashlib.md5(frame.read_bytes()).hexdigest() if frame.exists() else ""  # noqa: E731

            async def frames(seconds):
                seen = set()
                for _ in range(seconds * 2):
                    try:
                        seen.add(digest())
                    except OSError:
                        pass
                    await asyncio.sleep(0.5)
                return len(seen - {""})

            await asyncio.sleep(3)
            n = await frames(6)
            check("3 looked at: the window draws", n >= 3, f"{n} pictures in 6 s")
            is_browser = lambda c: "chrom" in c.lower() and str(RUN / "profile") in c or "--type=" in c  # noqa: E731
            watched = await used(me, 8, is_browser)
            hide = "h=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>h});document.dispatchEvent(new Event('visibilitychange'))}"
            await page.evaluate(hide, True)
            await asyncio.sleep(7)
            n = await frames(6)
            unwatched = await used(me, 8, is_browser)
            still = await page.locator("#grid .card.k-browser").count()  # a desktop the user has open is on the grid too
            check("4 page in the background: no pictures drawn, the screen stays listed", n <= 1 and still == 1, f"{n} pictures, {still} screens")
            print(f"CPU browser window: looked at {watched:.1f} %, not looked at {unwatched:.1f} % of a core")
            old = digest()
            await page.evaluate(hide, False)
            await asyncio.sleep(3)
            check("5 back in front: a fresh picture within 3 s", digest() != old and not await page.locator("#grid .card.k-browser .wait:visible").count())
            await call(s, "browser_close", window="w")

            sess = (await call(s, "start_session"))["data"]
            sid = sess["session_id"]
            hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp"]))["data"]["window"]["hwnd"]
            img = page.locator("#grid .card", has_text=sess["desktop"]).locator(".screen img")
            await page.wait_for_function("[...document.querySelectorAll('#grid .card .screen img')].some(i=>i.naturalWidth>200)", timeout=20000)
            await asyncio.sleep(5)
            one = await img.first.screenshot()
            appcpu = await used(psutil.Process(app.pid), 8, lambda c: "viewer" in c)
            print(f"CPU still hidden desktop on screen: {appcpu:.1f} % of a core (the app and its capture)")
            target = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
            found = await call(s, "find_elements", target=target, keywords=["Customer name"])
            ref = found["data"]["results"][0]["matches"][0]["ref"]
            await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": ref}, value="Seen at once")
            await asyncio.sleep(2.5)
            two = await img.first.screenshot(path=str(RUN / "changed.png"))
            check("6 a change on a desktop that stood still shows within 2.5 s", one != two)
            for p in captures():
                p.kill()
            await asyncio.sleep(10)
            await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": ref}, value="After a restart")
            await asyncio.sleep(2.5)
            check("6b the capture was killed: the open page goes on with its replacement", await img.first.screenshot() != two)
            await b.close()
        for _ in range(30):
            left = captures()
            if not left:
                break
            await asyncio.sleep(1)
        check("7 page closed: the desktop's capture ends", not left)
        await call(s, "end_session", session_id=sid)
        sid = None
        check("8 nothing went wrong in the app", not (RUN / "viewer_stderr.log").read_text().strip())
    finally:
        if sid:
            await call(s, "end_session", session_id=sid)
        surface.shutdown()
        app.terminate()
        web.shutdown()
    ok = sum(c for _, c in CHECKS)
    print(f"\n{ok}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    sys.exit(0 if ok == len(CHECKS) else 1)


if __name__ == "__main__":
    asyncio.run(main())
