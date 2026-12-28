"""B23: a step that may or may not have happened is never re-run without the user.

Scratch DB and logs, headless private Chromium, guard off (the slow order button must really be pressed), a local order
page whose POST the probe can make slow. A Chop (open page, type amount, click "Place order") is recorded through the MCP
tool layer; a child process replays it and is killed while the order POST is in flight. Then, in this process: the
store's orphan sweep marks the click uncertain (the typing step stays passed); the next replay asks the user first,
Reject runs nothing, Approve runs it and clears the doubt, the replay after that asks nothing. With fake tools: a sending
step that times out is uncertain and not held for repair; an idempotent one that times out is a plain failure.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_uncertain_steps.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_uncertain_steps")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true",
                  CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_GUARD_ENABLED="false", CHOPPER_GUARD_APPROVE_TIMEOUT_S="60", CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_REPAIR_HOLD_S="0", CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))
import psutil  # noqa: E402

from chopper.core import usertasks  # noqa: E402
from chopper.core.errors import Code  # noqa: E402
from chopper.core.result import err, ok  # noqa: E402
from chopper.db.store import SqliteChopStore, StepSpec  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.trajectory import replay as replayer  # noqa: E402

SENT: list[str] = []
SLOW = threading.Event()
ARRIVED = threading.Event()
PAGE = ("<title>order</title><form method=post action=/sent><label>Amount <input name=amount aria-label='Amount'>"
        "</label><button type=submit>Place order</button></form>")
CHECKS: list[tuple[str, bool]] = []
CHILD = """
import asyncio, json, sys
from chopper.mcp.server import build_server
out = asyncio.run(build_server().call_tool("replay", {"slug": "probe-order"}))
print(out.content[0].text[:300])
"""


class Handler(BaseHTTPRequestHandler):
    def _reply(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        self._reply(PAGE)

    def do_POST(self):
        SENT.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
        ARRIVED.set()
        if SLOW.is_set():
            time.sleep(30)  # the server is killed meanwhile
        self._reply("<title>sent</title><p>received</p>")

    def log_message(self, *a):
        pass


def check(name, cond, info=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:250], flush=True)
    return out


async def ref(s, keyword, action):
    found = await call(s, "find_elements", target={"surface": "browser"}, keywords=[keyword])
    return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if action in m["actions"])


def outcomes(run_id):
    return dict(sqlite3.connect(RUN / "chopper.db").execute(
        "select s.step_key, r.outcome from step_result r join step s on s.id = r.step_id where r.run_id = ?",
        (run_id,)).fetchall())


async def replay_with(s, decision):
    """Replay; if it asks about an uncertain step, answer. Returns (result, the question or None)."""
    job = asyncio.create_task(call(s, "replay", slug="probe-order"))
    asked = None
    for _ in range(40):
        await asyncio.sleep(0.25)
        asked = next((t for t in usertasks.open_tasks() if "may or may not" in t.reason), None)
        if asked or job.done():
            break
    if asked:
        usertasks.decide(asked.id, decision)
    return await job, asked


def fake_timeouts():
    """Unit-level: a sending step that times out is uncertain, an idempotent one is a plain failure."""
    store = SqliteChopStore(RUN / "fake.db")
    for slug, action, idem in (("fake-send", "browser_click", False), ("fake-read", "browser_read_text", True)):
        chop = store.create_chop(slug, slug)
        vid = store.add_version(chop, [StepSpec("s001", "browser", action, {}, {"ref": "e1"}, idem)], "recorder")
        store.set_version_status(vid, "verified")
    class Tools(dict):
        def __missing__(self, name):  # the failure bundle's helpers (get_ui_tree, screenshot, ...): nothing to see
            return lambda **kw: err(Code.BROWSER, "no page")
    tools = Tools(browser_click=lambda ref, window="main": err(Code.TIMEOUT, "no answer in time"),
                  browser_read_text=lambda ref, window="main": err(Code.TIMEOUT, "no answer in time"))
    send = replayer.replay("fake-send", store, tools)
    read = replayer.replay("fake-read", store, tools)
    doubt = store.uncertain("fake-send")
    return (send["error"]["details"].get("uncertain") and "held_for_repair_s" not in send["error"]["details"]
            and len(doubt) == 1 and not store.uncertain("fake-read") and "uncertain" not in read["error"]["details"])


async def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/order"
    s = build_server()
    try:
        await call(s, "record_start", slug="probe-order", title="probe: place an order")
        await call(s, "browser_navigate", url=url)
        await call(s, "browser_type", ref=await ref(s, "Amount", "type"), text="100")
        await call(s, "browser_click", ref=await ref(s, "Place order", "click"))
        rec = await call(s, "record_stop")
        await call(s, "browser_close")
        check("1 recorded: open, type, click Place order (the order arrived once)", rec["ok"] and SENT == ["amount=100"])

        SLOW.set()
        ARRIVED.clear()
        child = subprocess.Popen([sys.executable, "-c", CHILD], env=os.environ.copy(), stdout=subprocess.PIPE,
                                 stderr=open(RUN / "child_stderr.log", "w"))
        arrived = await asyncio.to_thread(ARRIVED.wait, 90)
        tree = psutil.Process(child.pid).children(recursive=True)
        child.kill()
        for p in tree:
            try:
                p.kill()
            except psutil.Error:
                pass
        child.wait(10)
        _, left = psutil.wait_procs(tree, timeout=15)  # TerminateProcess returns before the process is gone
        SLOW.clear()
        check("2 the child's replay sent the order and was killed while it was in flight",
              arrived and len(SENT) == 2 and not left, f"still alive: {left}")

        run_id = sqlite3.connect(RUN / "chopper.db").execute(
            "select id from run order by rowid desc limit 1").fetchone()[0]
        before = outcomes(run_id)
        sweep = asyncio.create_task(replay_with(s, "reject"))  # a replay sweeps runs of dead processes first
        await asyncio.sleep(1.5)
        after = outcomes(run_id)
        state = sqlite3.connect(RUN / "chopper.db").execute("select state from run where id = ?", (run_id,)).fetchone()[0]
        check("3 the click was 'started' when killed; the sweep made it uncertain, the typing stayed passed, run failed",
              before.get("s003") == "started" and after.get("s003") == "uncertain" and after.get("s002") == "passed"
              and state == "failed", f"{before} -> {after}, {state}")

        out, asked = await sweep
        check("4 the next replay asked first, naming the step; Reject ran nothing (no new order)",
              asked and "s003 (browser_click)" in asked.reason and not out["ok"] and len(SENT) == 2,
              asked.reason if asked else out)
        out, asked = await replay_with(s, "approve")
        check("5 asked again (still uncertain); Approve ran it: a new order, completed", asked and out["ok"]
              and out["data"]["state"] == "completed" and len(SENT) == 3, json.dumps(out)[:200])
        out, asked = await replay_with(s, "approve")
        check("6 cleared: the replay after that asked nothing", not asked and out["ok"] and len(SENT) == 4)

        rows = dict(sqlite3.connect(RUN / "chopper.db").execute(
            "select kind, count(*) from audit_event group by kind").fetchall())
        check("7 audit: one uncertain_cleared", rows.get("uncertain_cleared") == 1, str(rows))
        check("8 a sending step that timed out is uncertain and not held; an idempotent one is a plain failure",
              fake_timeouts())
        check("9 no task left open", not usertasks.open_tasks())
    finally:
        await call(s, "browser_close")
        server.shutdown()
    print(f"\n{sum(ok for _, ok in CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return all(ok for _, ok in CHECKS)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
