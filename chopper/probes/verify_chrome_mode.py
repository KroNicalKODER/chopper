"""Chrome mode: Chopper's shared browser is the user's installed Google Chrome on a scratch Chopper profile, attached
over CDP. Windows, logins persisting, guardrails, tasks, Mission Control's mode flag, clean shutdown; the user's own
Chrome is never touched. A Chrome window appears minimized on the taskbar; do not click it while this runs.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_chrome_mode.py   (cwd = chopper/)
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

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_chrome_mode")
RUN.mkdir(parents=True)
PORT = 8803
PROFILE = RUN / "chrome_profile"
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_BROWSER_MODE="chrome", CHOPPER_BROWSER_HEADLESS="false",
                  CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false", CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(PROFILE),
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from focus_watch import FocusWatch  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

PAGES = {
    "/cookie": ("<title>cookie</title><p id=k>none</p><script>if(!document.cookie.includes('chopper=1'))"
                "{document.cookie='chopper=1; max-age=3600; path=/'}else{k.textContent='remembered'}</script>"),
    "/form": "<title>form</title><form method=post action=/sent><input aria-label='Name'><button type=submit>Send</button></form>",
}
SENT: list[str] = []
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGES.get(self.path, "<title>page</title><p>page</p>").encode())

    def do_POST(self):
        SENT.append(self.path)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:200])
    return out


def chopper_chrome():
    """chrome.exe processes on the scratch profile (never the user's own Chrome)."""
    out = []
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if (p.info["name"] or "").lower() == "chrome.exe" and str(PROFILE) in " ".join(p.info["cmdline"] or []):
                out.append(p)
        except psutil.Error:
            pass
    return out


def users_chrome():
    return {p.pid for p in psutil.process_iter(["name", "cmdline"])
            if (p.info["name"] or "").lower() == "chrome.exe" and str(PROFILE) not in " ".join(p.info["cmdline"] or [])}


def evaluate(window, js):
    return surface._run(window, lambda w: surface.ok({"v": w.page.evaluate(js)}))["data"]["v"]


def window_state(window):
    def go(w):
        cdp = w.page.context.new_cdp_session(w.page)
        try:
            wid = cdp.send("Browser.getWindowForTarget")["windowId"]
            return surface.ok({"id": wid, "s": cdp.send("Browser.getWindowBounds", {"windowId": wid})["bounds"]["windowState"]})
        finally:
            cdp.detach()
    return surface._run(window, go)["data"]


async def ref(s, keyword, window):
    found = await call(s, "find_elements", target={"surface": "browser", "window": window}, keywords=[keyword])
    return found["data"]["results"][0]["matches"][0]["ref"]


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    users_before = users_chrome()
    s = build_server()
    try:
        with FocusWatch(str(PROFILE)) as focus:
            out = await call(s, "browser_navigate", url=f"{base}/page", window="a")
        procs = chopper_chrome()
        main_cmd = next((" ".join(p.cmdline()) for p in procs if "--type=" not in " ".join(p.cmdline())), "")
        check(f"the user's Google Chrome runs Chopper's window, on the Chopper profile ({len(procs)} processes)",
              out["ok"] and "Google\\Chrome\\Application\\chrome.exe" in main_cmd and str(PROFILE) in main_cmd)
        webdriver = evaluate("a", "navigator.webdriver")
        check(f"started as a normal Chrome, no Playwright launch switches (navigator.webdriver is {webdriver}: Chrome "
              "reports remote control itself)", "--enable-automation" not in main_cmd and "--remote-debugging-pipe" not in main_cmd)
        with FocusWatch(str(PROFILE)) as second:
            await call(s, "browser_navigate", url=f"{base}/page", window="b")
        check(f"starting Chrome and opening windows never took the focus ({focus.seen}, {second.seen} times in front)",
              not focus.seen and not second.seen)
        sa, sb = window_state("a"), window_state("b")
        check(f"two task windows, separate and minimized ({sa}, {sb})",
              sa["id"] != sb["id"] and sa["s"] == sb["s"] == "minimized")
        await asyncio.sleep(2)
        mc = api("GET", "/api/browser")
        check(f"Mission Control streams both and flags Chrome mode ({mc['mode']}, {len(mc['windows'])} windows)",
              mc["mode"] == "chrome" and len(mc["windows"]) == 2)

        await call(s, "browser_navigate", url=f"{base}/form", window="a")
        held = await call(s, "browser_click", ref=await ref(s, "Send", "a"), window="a")
        check("guardrails hold a submit in Chrome too", not held["ok"] and held["error"]["code"] == "APPROVAL" and not SENT)
        api("POST", "/api/tasks/decide", {"id": held["error"]["details"]["task_id"], "decision": "reject"})

        task = await call(s, "request_user_browser", reason="log in here", window="b")
        api("POST", "/api/tasks/decide", {"id": task["data"]["task_id"], "decision": "show"})
        await asyncio.sleep(2)
        shown = window_state("b")["s"]
        api("POST", "/api/tasks/decide", {"id": task["data"]["task_id"], "decision": "done"})
        await asyncio.sleep(2)
        check(f"a login task raises the Chrome window and puts it away ({shown} -> {window_state('b')['s']})",
              shown == "normal" and window_state("b")["s"] == "minimized")

        await call(s, "browser_navigate", url=f"{base}/cookie", window="a")  # sets the session cookie
        started = api("POST", "/api/chrome/signin", {})
        await asyncio.sleep(3)
        mains = [" ".join(p.cmdline()) for p in chopper_chrome() if "--type=" not in " ".join(p.cmdline())]
        check(f"Sign in: Chopper's Chrome closed, the profile opened in a plain Chrome without remote control "
              f"({len(mains)} browser process)", started.get("ok") and api("GET", "/api/browser")["signin_open"]
              and len(mains) == 1 and "--remote-debugging-port" not in mains[0])
        api("POST", "/api/chrome/signin", {"done": True})
        await asyncio.sleep(2)
        back = await call(s, "browser_navigate", url=f"{base}/cookie", window="a")
        found = await call(s, "find_elements", target={"surface": "browser", "window": "a"}, keywords=["remembered"])
        check("Done signing in: plain Chrome closed, Chopper's Chrome back on the same profile with the session",
              back["ok"] and not api("GET", "/api/browser")["signin_open"]
              and any(r["matches"] for r in found["data"]["results"]))
        surface.shutdown()
        await asyncio.sleep(2)
        gone = not chopper_chrome()
        await call(s, "browser_navigate", url=f"{base}/cookie", window="a")
        found = await call(s, "find_elements", target={"surface": "browser", "window": "a"}, keywords=["remembered"])
        check(f"Chopper's Chrome closes on shutdown and keeps logins across restarts (closed: {gone})",
              gone and any(r["matches"] for r in found["data"]["results"]))
    finally:
        surface.shutdown()
        viewer.terminate()
        srv.shutdown()
    await asyncio.sleep(2)
    left = chopper_chrome()
    check(f"no Chopper Chrome left ({[p.pid for p in left]}); the user's own Chrome untouched",
          not left and users_before <= users_chrome() | users_before and users_before == (users_chrome() & users_before))
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
