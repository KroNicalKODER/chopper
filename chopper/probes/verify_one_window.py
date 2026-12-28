"""One browser window per site: an agent that asks for a second window on a site it has open gets the open one and is told;
a second one needs a reason. Unsent input and pages waiting for the user are left alone; replays keep their own windows.
Headless private Chromium, local pages, through the MCP tool layer. Run: .\\.venv\\Scripts\\python.exe probes\\verify_one_window.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_one_window")
(RUN / "logs").mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true",
                  CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_SCREENS_HANDOVER="false", CHOPPER_VIEWER_PORT="8843",
                  CHOPPER_VIEWER_LOCK="false")

from chopper.core import usertasks  # noqa: E402
from chopper.db.store import SqliteChopStore  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS = []


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<title>{self.path}</title><p>page {self.path}</p><label>Note <input></label>".encode())

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    site, other = f"http://127.0.0.1:{srv.server_port}", f"http://localhost:{srv.server_port}"
    names = lambda: sorted(surface._WINDOWS)  # noqa: E731
    s = build_server()

    async def call(name, **args):
        out = json.loads((await s.call_tool(name, args)).content[0].text)
        print(f"  {name}: {out['error']}") if not out["ok"] else None
        return out

    async def go(url, window, **more):
        return await call("browser_navigate", url=url, window=window, **more)

    try:
        await call("record_start", slug="one-window", title="one window")
        await go(f"{site}/1", "ig")
        r = await go(f"{site}/2", "ig2")
        check(f"a second window on the same site: the open one is used and the agent is told ({names()})",
              r["ok"] and names() == ["ig"] and r["data"]["window"] == "ig" and r["data"]["url"].endswith("/2")
              and "second_window_reason" in r["data"].get("note", ""))
        await call("record_stop")
        steps = [x.inputs for x in SqliteChopStore().latest_verified("one-window").steps]
        check(f"the recording names the window really used ({[x['window'] for x in steps]})", [x["window"] for x in steps] == ["ig", "ig"]
              and not any("second_window_reason" in x for x in steps))
        r = await go(f"{other}/1", "shop")
        check(f"another site gets its own window ({names()})", r["ok"] and names() == ["ig", "shop"] and "note" not in r["data"])
        r = await go(f"{site}/3", "ig3", second_window_reason="compare two pages")
        check(f"with a reason a second window opens ({names()})", r["ok"] and names() == ["ig", "ig3", "shop"])

        for w in ("ig3", "shop"):
            await call("browser_close", window=w)
        burst = await asyncio.gather(*(go(f"{other}/{n}", f"b{n}") for n in range(4)))
        check(f"four calls at once open one window ({names()})", all(x["ok"] for x in burst) and len(names()) == 2)

        found = await call("find_elements", target={"surface": "browser", "window": "ig"}, keywords=["textbox"])
        await call("browser_type", ref=found["data"]["results"][0]["matches"][0]["ref"], text="half written", window="ig")
        r = await go(f"{site}/4", "ig4")
        kept = surface._run("ig", lambda w: surface.ok({"v": w.page.locator("input").input_value()}))["data"]["v"]
        check(f"a page with unsent input is not replaced ({names()})", r["ok"] and "ig4" in names() and kept == "half written")

        b = next(n for n in names() if n.startswith("b"))
        t = (await call("request_user_browser", reason="log in", window=b, kind="login"))["data"]["task_id"]
        r = await go(f"{other}/9", "wait2")
        check(f"a page waiting for the user is not replaced ({names()})", r["ok"] and "wait2" in names())
        usertasks.cancel(t)

        before = names()
        peak, stop = [0], threading.Event()

        def watch():
            while not stop.wait(0.02):
                peak[0] = max(peak[0], len(set(surface._WINDOWS) - set(before)))
        threading.Thread(target=watch, daemon=True).start()
        r = await call("replay_many", runs=[{"slug": "one-window"}] * 3)
        stop.set()
        done = json.dumps(r["data"]).count('"completed"')
        check(f"three replays on that site each have their own window (peak {peak[0]}, {done} completed)", r["ok"] and done >= 3 and peak[0] == 3 and names() == before)
    finally:
        for name in list(surface._WINDOWS):
            surface.close(name, handover=False)
        surface.shutdown()
        srv.shutdown()
    print(f"\n{sum(c for _, c in CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return all(c for _, c in CHECKS)


if __name__ == "__main__":
    ok = asyncio.run(main())
    sys.stdout.flush()
    os._exit(0 if ok else 1)
