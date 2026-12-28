"""Real browser window: minimized launch, persistent profile, profile lock, bot-check hint, the chat handoff, search, and
no listening sockets. MCP tool layer in process, Mission Control as a subprocess with the stub agent, scratch profile.
A minimized Chromium window appears on the taskbar and comes up once (the Show step); do not click it while this runs.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_real_window.py   (cwd = chopper/)
"""
import asyncio
import hashlib
import http.client
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_real_window")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT="8798",
                  CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false", CHOPPER_BROWSER_MODE="chromium",
                  CHOPPER_BROWSER_PROFILE_DIR=str(RUN / "profile"), CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))
PORT = 8798

os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
from playwright.async_api import async_playwright  # noqa: E402

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from focus_watch import FocusWatch  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.core import usertasks  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

PAGES = {
    "/clock": "<title>clock</title><h1 id=c style='font-size:90px'></h1><script>setInterval(()=>c.textContent=Date.now(),100)</script>",
    "/cookie": ("<title>cookie</title><p id=k>none</p><script>if(!document.cookie.includes('chopper=1'))"
                "{document.cookie='chopper=1; max-age=3600; path=/'}else{k.textContent='remembered'}</script>"),
    "/captcha": "<title>Check</title><p>Please complete the CAPTCHA to continue.</p>",
}
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGES.get(self.path, "<title>404</title>").encode())

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    headers = {"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"}
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None, headers=headers)
    return json.loads(c.getresponse().read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:260])
    return out


def window_state():
    def go():
        page = surface._WINDOWS["main"].page
        cdp = page.context.new_cdp_session(page)
        try:
            wid = cdp.send("Browser.getWindowForTarget")["windowId"]
            return surface.ok({"state": cdp.send("Browser.getWindowBounds", {"windowId": wid})["bounds"]["windowState"]})
        finally:
            cdp.detach()
    return surface._run("main", lambda w: go())["data"]["state"]


def listeners():
    out = set()
    for p in psutil.process_iter(["exe"]):
        try:
            if "ms-playwright" in (p.info["exe"] or ""):
                out |= {(c.laddr.ip, c.laddr.port) for c in p.net_connections(kind="inet")
                        if c.status == psutil.CONN_LISTEN or (c.type == 2 and not c.raddr)}
        except psutil.Error:
            pass
    return out


async def wait_task(task_id, state, timeout=8):
    for _ in range(int(timeout / 0.25)):
        t = usertasks.get(task_id)
        if t and t.state == state:
            return t
        await asyncio.sleep(0.25)
    return usertasks.get(task_id)


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        with FocusWatch("ms-playwright") as focus:
            await call(s, "browser_navigate", url=f"{base}/clock")
        state = window_state()
        check(f"real window opened minimized ({state}) and never took the focus ({focus.seen} times in front)",
              state == "minimized" and not focus.seen)
        frames = set()
        for _ in range(6):
            surface.WATCHED_FILE.touch()  # as if someone looked at the Chopper app
            await asyncio.sleep(1)
            try:
                frames.add(hashlib.md5(surface.frame_file(surface._WINDOWS["main"].key).read_bytes()).hexdigest())
            except OSError:
                pass
        check(f"minimized window keeps streaming ({len(frames)} different frames in 6 s)", len(frames) >= 3)
        socks = listeners()
        check(f"only the loopback debugging port listens, so no firewall prompt ({sorted(socks)})",
              len(socks) == 1 and all(ip == "127.0.0.1" for ip, _ in socks))

        await call(s, "browser_navigate", url=f"{base}/cookie")
        await call(s, "browser_close")
        await call(s, "browser_navigate", url=f"{base}/cookie")
        found = await call(s, "find_elements", target={"surface": "browser"}, keywords=["paragraph"])
        text = (await call(s, "browser_read_text", ref=found["data"]["results"][0]["matches"][0]["ref"]))["data"]["text"]
        check(f"persistent profile: cookie survived a browser restart ('{text}')", text == "remembered")

        other = subprocess.run([sys.executable, "-c", "from chopper.surfaces.browser import surface as s; import json; "
                                "s.navigate('" + base + "/cookie', 'other'); "
                                "f = s.BrowserDiscovery().find_elements(s.BrowserTarget(surface='browser', window='other'), ['paragraph'], 1); "
                                "r = f['data']['results'][0]['matches'][0]['ref']; "
                                "print('RESULT', s.read_text(r, 0, None, 'other')['data']['text']); s.shutdown()"],
                               capture_output=True, text=True, env=os.environ.copy(), timeout=120)
        line = next((x for x in other.stdout.splitlines() if x.startswith("RESULT")), other.stderr[-200:])
        check(f"a second Chopper process joins the shared browser and is logged in too ({line[:80]})",
              line == "RESULT remembered")

        nav = await call(s, "browser_navigate", url=f"{base}/captcha")
        check("a bot-check page returns user_needed", nav["data"].get("user_needed") == "captcha")

        req = await call(s, "request_user_browser", reason="solve the test captcha")
        await asyncio.sleep(2)
        tid = req["data"]["task_id"]
        hos = api("GET", "/api/tasks")["tasks"]
        check("Mission Control lists the task for the user", len(hos) == 1 and hos[0]["reason"] == "solve the test captcha"
              and hos[0]["screen"].startswith("browser:") and req["data"]["waiting_for_user"])
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.wait_for_selector(".card.needs .task", timeout=10000)
            await page.screenshot(path=str(RUN / "task_under_screen.png"))
            await page.click(".card.needs .task button:text('Show browser')")
            ho = await wait_task(tid, "showing")
            ws = (ho.result or {}).get("data", {}).get("window_state") if ho else None
            check(f"Show browser: the window came up ({ws}), still on the captcha page",
                  ws == "normal" and window_state() == "normal")
            await asyncio.sleep(1)
            await page.click(".card.needs .task button:text('Done')")
            ho = await wait_task(tid, "done")
            await asyncio.sleep(4)
            events = api("GET", "/api/chat")["events"]
            ws = (ho.result or {}).get("data", {}).get("window_state") if ho else None
            check(f"Done: window minimized again ({ws}), the task is gone, the agent was told",
                  ws == "minimized" and window_state() == "minimized"
                  and not await page.locator(".card.needs").count()
                  and any(e["kind"] == "user" and "login in window 'main' (solve the test captcha): done" in e["text"]
                          for e in events))
            await b.close()

        out = await call(s, "web_search", query="Playwright Python documentation", max_results=3)
        d = out.get("data") or {}
        print("real window search:", d.get("engine"), "skipped:", d.get("skipped"))
        check(f"web_search in the real window answered ({d.get('engine')})", out["ok"] and d["results"])
    finally:
        await call(s, "browser_close")
        surface.shutdown()
        viewer.terminate()
        srv.shutdown()
    await asyncio.sleep(2)
    left = [p.pid for p in psutil.process_iter(["exe"]) if "ms-playwright" in (p.info["exe"] or "")]
    check(f"no browser process left ({left})", not left)
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
