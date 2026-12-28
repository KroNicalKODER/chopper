"""Screens stay until the user closes them (2026-11-06): a hidden desktop or browser window an agent is done with is
handed to Mission Control and closes only on its x; the x also closes a screen an agent is still using.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_screen_handover.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_screen_handover")
RUN.mkdir(parents=True)
PORT = 8804
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_BROWSER_MODE="chromium", CHOPPER_BROWSER_PROFILE_DIR=str(RUN / "profile"),
                  CHOPPER_GUARD_ENABLED="false", CHOPPER_SCREENS_HANDOVER="true", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))

from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS: list[tuple[str, bool]] = []
CANVAS = [sys.executable, "-m", "chopper.testapp", "--canvas"]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<title>{self.path}</title><p>page {self.path}</p>".encode())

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


async def until(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        await asyncio.sleep(0.5)
    return False


def alive(pid):
    return psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE


async def desktop_session(s):
    sess = (await call(s, "start_session"))["data"]
    app = (await call(s, "launch_app", session_id=sess["session_id"], argv=CANVAS))["data"]["window"]
    return sess, app["pid"]


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    left: list[int] = []
    try:
        await asyncio.sleep(2)
        # 1 end_session hands the desktop over: worker and app stay, Mission Control marks it finished; x closes it
        sess, app = await desktop_session(s)
        desk, worker = sess["desktop"], sess["worker_pid"]
        left += [worker, app]
        ended = await call(s, "end_session", session_id=sess["session_id"])
        await asyncio.sleep(2)
        st = api("GET", f"/api/status?desktop={desk}")
        check(f"1a end_session hands the screen over: worker and app alive, listed, finished ({st.get('finished')})",
              ended["data"]["handed_over"] and alive(worker) and alive(app)
              and desk in api("GET", "/api/desktops")["desktops"] and st["finished"])
        closed = api("POST", "/api/screens/close", {"desktop": desk})
        gone = await until(lambda: not alive(worker) and not alive(app) and desk not in api("GET", "/api/desktops")["desktops"])
        check(f"1b the user's x closes it: app and worker exit, the desktop is gone ({closed})", closed["ok"] and gone)

        # 2 x on a desktop an agent is still using: its next call says the user closed it
        sess, app = await desktop_session(s)
        left += [sess["worker_pid"], app]
        api("POST", "/api/screens/close", {"desktop": sess["desktop"]})
        gone = await until(lambda: not alive(sess["worker_pid"]) and not alive(app))
        after = await call(s, "list_windows", session_id=sess["session_id"])
        check("2 x on a running desktop: its apps close and the agent's next call is told the session ended",
              gone and not after["ok"] and "closed this screen" in after["error"]["message"])
        try:
            await call(s, "end_session", session_id=sess["session_id"])
        except Exception:
            pass

        # 3 the agent's process dies without end_session: the screen stays
        child = textwrap.dedent(f"""
            import json, os
            from chopper.surfaces.desktop import session
            sess = session.start_session()
            win = sess.client.call("launch_app", {{"argv": {CANVAS!r}}})["data"]["window"]
            print(json.dumps({{"desktop": sess.desktop_name, "worker": sess.describe()["worker_pid"], "app": win["pid"]}}), flush=True)
            os._exit(0)
        """)
        out = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, env=os.environ.copy(), timeout=120)
        info = json.loads(out.stdout.strip().splitlines()[-1])
        left += [info["worker"], info["app"]]
        await asyncio.sleep(2)
        check("3 the agent's process exits without end_session: worker and app stay, the screen is listed",
              alive(info["worker"]) and alive(info["app"]) and info["desktop"] in api("GET", "/api/desktops")["desktops"])
        api("POST", "/api/screens/close", {"desktop": info["desktop"]})
        await until(lambda: not alive(info["worker"]))

        # 4 browser_close hands the window over: Mission Control keeps it, marked finished; x closes the page
        await call(s, "browser_navigate", url=f"{base}/kept", window="h")
        handed = await call(s, "browser_close", window="h")
        kept = []
        await until(lambda: kept.extend(w for w in api("GET", "/api/browser")["windows"] if w["kept"]) or kept, 20)
        port = surface._port_alive()
        def pages():
            c = http.client.HTTPConnection("127.0.0.1", int(port), timeout=5)
            c.request("GET", "/json/list")
            return [t["url"] for t in json.loads(c.getresponse().read()) if t["type"] == "page"]
        check(f"4a browser_close hands the window over: Mission Control streams it as finished ({[w['name'] for w in kept]})",
              handed["ok"] and handed["data"].get("handed_over") == ["h"] and len(kept) == 1
              and f"{base}/kept" in pages())
        api("POST", "/api/screens/close", {"browser": kept[0]["key"]})
        closed = await until(lambda: f"{base}/kept" not in pages() and not any(w["kept"] for w in api("GET", "/api/browser")["windows"]))
        check("4b the user's x closes the kept page", closed)

        # 5 x on a window an agent is still using: the next call is told, the one after opens a new window
        await call(s, "browser_navigate", url=f"{base}/live", window="live")
        await asyncio.sleep(2)
        live = [w for w in api("GET", "/api/browser")["windows"] if w["name"] == "live"]
        api("POST", "/api/screens/close", {"browser": live[0]["key"]})
        await until(lambda: f"{base}/live" not in pages())
        told = await call(s, "browser_navigate", url=f"{base}/live", window="live")
        again = await call(s, "browser_navigate", url=f"{base}/live2", window="live")
        check("5 x on a running browser window: the agent is told the user closed it, then may open a new one",
              not told["ok"] and "user closed" in told["error"]["message"] and again["ok"])
    finally:
        surface.shutdown()
        viewer.terminate()
        srv.shutdown()
    for _ in range(30):  # workers exit on their own after cleanup; give a slow exit up to 15 s
        stray = [p for p in left if alive(p)]
        if not stray:
            break
        await asyncio.sleep(0.5)
    check(f"no worker or app left ({stray})", not stray)
    for p in stray:
        psutil.Process(p).kill()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
