"""Browser windows: parallel browser Chops, each in its own window of one shared browser; a held failure next to a running
replay; a handoff that acts on its own window only. Real minimized windows, scratch profile and DB, local pages, Mission
Control subprocess with the stub agent. Windows appear on the taskbar; do not click them while this runs.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_browser_windows.py   (cwd = chopper/)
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
from urllib.parse import parse_qs, urlparse

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_browser_windows")
RUN.mkdir(parents=True)
PORT = 8799
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT),
                  CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false", CHOPPER_BROWSER_MODE="chromium",
                  CHOPPER_BROWSER_PROFILE_DIR=str(RUN / "profile"), CHOPPER_REPAIR_HOLD_S="120",
                  CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))

os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

SEEN: list[str] = []
BROKEN = {"on": False}
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/seen":
            SEEN.append(parse_qs(u.query)["m"][0])
            body = "ok"
        elif u.path == "/form":
            label = "Note" if BROKEN["on"] else "Message"
            body = (f"<title>form</title><label>{label} <input aria-label='{label}' "
                    "onchange=\"fetch('/seen?m='+encodeURIComponent(this.value))\"></label>")
        else:
            body = "<title>page</title><p>page</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")  # same URL in several windows: Chromium's cache would queue them
        self.end_headers()
        self.wfile.flush()
        if u.path == "/form":
            time.sleep(2.0)  # a slow page (body after the headers), so parallel runs show
        self.wfile.write(body.encode())

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:220])
    return out


def window_state(name):
    def go(w):
        cdp = w.page.context.new_cdp_session(w.page)
        try:
            wid = cdp.send("Browser.getWindowForTarget")["windowId"]
            state = cdp.send("Browser.getWindowBounds", {"windowId": wid})["bounds"]["windowState"]
            if state == "maximized" and sys.platform == "darwin":  # says so minimized too, when it fills the screen
                state = "normal" if w.user_control else "minimized"
            return surface.ok({"s": state})
        finally:
            cdp.detach()
    return surface._run(name, go)["data"]["s"]


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        await call(s, "record_start", slug="note", title="type a message on a slow page", params={"msg": "hello"})
        await call(s, "browser_navigate", url=f"{base}/form")
        found = await call(s, "find_elements", target={"surface": "browser"}, keywords=["Message"])
        ref = next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if "type" in m["actions"])
        await call(s, "browser_type", ref=ref, text="hello", submit=True)
        await call(s, "browser_close")
        await call(s, "record_stop")
        SEEN.clear()

        t0 = time.perf_counter()
        for i in range(3):
            await call(s, "replay", slug="note", params={"msg": f"seq-{i}"})
        seq = time.perf_counter() - t0

        peak, stop, linked = [0], threading.Event(), set()

        def watch():
            while not stop.is_set():
                try:
                    keys = [w["key"] for w in api("GET", "/api/browser")["windows"] if w["name"].startswith("r")]
                    peak[0] = max(peak[0], len(keys))
                    for r in api("GET", "/api/runs")["runs"]:  # the page links a run to a window the same way
                        pre = (r.get("screens") or {}).get("browser_prefix")
                        if pre and sum("_" + pre in k for k in keys) == 1:
                            linked.add(r["run_id"])
                except OSError:
                    pass
                time.sleep(0.3)
        threading.Thread(target=watch, daemon=True).start()
        SEEN.clear()
        many = await call(s, "replay_many", runs=[{"slug": "note", "params": {"msg": f"par-{i}"}} for i in range(3)])
        stop.set()
        par = many["data"]["wall_s"]
        check("3 browser Chops in parallel: all green", many["data"]["all_ok"])
        check(f"and faster than one after another ({par:.1f} s vs {seq:.1f} s)", par < seq)  # how much depends on the computer
        check(f"each run typed its own value in its own window ({sorted(SEEN)})", sorted(SEEN) == ["par-0", "par-1", "par-2"])
        check(f"Mission Control showed the runs' windows at once (peak {peak[0]})", peak[0] >= 2)
        check(f"each run's strip links to exactly its own window ({len(linked)} runs)", len(linked) >= 3)
        check("every run's window closed after it", not [n for n in surface._WINDOWS if n.startswith("r")])

        BROKEN["on"] = True
        bad = await call(s, "replay", slug="note", params={"msg": "will-fail"})
        BROKEN["on"] = False
        held_id = bad["error"]["details"]["run_id"]
        good = await call(s, "replay", slug="note", params={"msg": "while-held"})
        held_windows = [n for n in surface._WINDOWS if n.startswith("r")]
        check(f"a held browser failure stays open while another browser replay completes (held windows {held_windows})",
              not bad["ok"] and good["ok"] and good["data"]["state"] == "completed" and len(held_windows) == 1)
        await call(s, "cancel_replay", run_id=held_id)
        check("cancel_replay closed the held run's window", not [n for n in surface._WINDOWS if n.startswith("r")])

        await call(s, "browser_navigate", url=f"{base}/page", window="a")
        await call(s, "browser_navigate", url=f"{base}/page", window="b")
        api("GET", "/api/chat")  # the hosted (stub) agent exists, so finished tasks are reported to it
        tid = (await call(s, "request_user_browser", reason="log in on b", window="b"))["data"]["task_id"]
        await asyncio.sleep(2)
        wins = {w["name"]: w for w in api("GET", "/api/browser")["windows"]}
        tasks = api("GET", "/api/tasks")["tasks"]
        check("the task shows on window b only", [t["screen"] for t in tasks] == ["browser:" + wins["b"]["key"]])
        api("POST", "/api/tasks/decide", {"id": tid, "decision": "show"})
        await asyncio.sleep(2.5)
        check(f"Show acts on b only (b {window_state('b')}, a {window_state('a')})",
              window_state("b") == "normal" and window_state("a") == "minimized")
        api("POST", "/api/tasks/decide", {"id": tid, "decision": "done"})
        await asyncio.sleep(4)
        events = api("GET", "/api/chat")["events"]
        check("Done minimizes b and tells the agent which window",
              window_state("b") == "minimized" and any(e["kind"] == "user" and "window 'b'" in e["text"] for e in events))

        socks = set()
        for p in psutil.process_iter(["exe"]):
            try:
                if "ms-playwright" in (p.info["exe"] or ""):
                    socks |= {(c.laddr.ip, c.laddr.port) for c in p.net_connections(kind="inet")
                              if c.status == psutil.CONN_LISTEN or (c.type == 2 and not c.raddr)}
            except psutil.Error:
                pass
        check(f"only the loopback debugging port listens ({sorted(socks)})", socks and all(ip == "127.0.0.1" for ip, _ in socks))

        # the user closes a window, then the whole browser: the next browser_navigate opens them again
        surface._run("a", lambda w: (w.page.close(), surface.ok({}))[1])
        again = await call(s, "browser_navigate", url=f"{base}/page", window="a")
        check("a window the user closed opens again on the next browser_navigate", again["ok"])
        surface._OWNER_EXEC.submit(lambda: surface._OWNER["context"].close()).result(timeout=30)
        await asyncio.sleep(1)
        relaunched = await call(s, "browser_navigate", url=f"{base}/page", window="a")
        other = await call(s, "browser_navigate", url=f"{base}/page", window="c")
        check("after the whole browser was closed, browser_navigate relaunches it", relaunched["ok"] and other["ok"])
    finally:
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
