"""The parts of Chopper every system has, the way an agent meets them: a plain MCP client starts the server as its own process.

Terminal, browser (a local page), recording, replaying with another value in a new server process, a repair after the page
changed, and commands that wait for the user (Approve and Reject through the Chopper app). Scratch data under artifacts/.
Run: python probes/verify_any_system.py   (Windows, Linux, macOS)
"""
import asyncio
import http.client
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import psutil
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_any_system")
RUN.mkdir(parents=True)
PORT, WINDOWS = 8812, sys.platform == "win32"
os.environ.update(CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_ARTIFACTS_DIR=str(RUN), CHOPPER_VIEWER_LOCK="false",
                  CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_VAULT_DB=str(RUN / "vault.db"), CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_AGENT_ADAPTER="stub", CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_BROWSER_PERSISTENT=os.environ.get("CHOPPER_BROWSER_PERSISTENT", "false"), CHOPPER_BROWSER_HEADLESS=os.environ.get("CHOPPER_BROWSER_HEADLESS", "true"))
HOME_CHECK = "import pathlib, sys; assert sys.argv[1] == str(pathlib.Path.home() / 'x'); print(6*7)"
LABEL, SENT, CHECKS = ["Customer"], [], []


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/typed":
            SENT.append(parse_qs(url.query)["v"][0])
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<!doctype html><title>Order</title><label>{LABEL[0]} <input onchange=\"fetch('/typed?v='+encodeURIComponent(value))\">"
                         "</label><button onclick=\"document.querySelector('p').textContent='Added'\">Add row</button><p>Empty</p>".encode())

    def log_message(self, *_):
        pass


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


def api(path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    c.request("POST" if body else "GET", path, json.dumps(body) if body else None, {"X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


class Agent:
    async def __aenter__(self):
        self.log = open(RUN / "server.log", "a", encoding="utf-8")
        self.io = stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "chopper.mcp.server"], env=dict(os.environ)), errlog=self.log)
        self.s = await ClientSession(*await self.io.__aenter__()).__aenter__()
        self.hello = await self.s.initialize()
        return self

    async def __aexit__(self, *exc):
        await self.s.__aexit__(None, None, None)
        await self.io.__aexit__(None, None, None)

    async def __call__(self, name, **args):
        text = (await self.s.call_tool(name, args)).content[0].text
        try:
            out = json.loads(text)
        except ValueError:
            out = {"ok": False, "error": {"message": text}}
        print(f"   {name} ok={out['ok']}" + ("" if out["ok"] else f" {json.dumps(out['error'])[:500]}"), flush=True)
        return out

    async def ref(self, word, action):
        found = await self("find_elements", target={"surface": "browser"}, keywords=[word])
        return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if action in m["actions"])


async def record_and_replay(url):
    async with Agent() as a:
        tools = {t.name for t in (await a.s.list_tools()).tools}
        check("1 the desktop tools are offered on Windows only", ("start_session" in tools) == WINDOWS and "browser_navigate" in tools, f"{len(tools)} tools")
        await a("record_start", slug="add-row", title="Add a row", params={"customer": "Blue Lamp"})
        out = await a("run_command", argv=[sys.executable, "-c", HOME_CHECK, str(Path.home() / "x")])  # a path with the user's name in it
        check("2 a command runs and its output comes back", out["ok"] and "42" in json.dumps(out["data"]))
        await a("browser_navigate", url=url)
        await a("browser_type", ref=await a.ref("Customer", "type"), text="Blue Lamp")
        await a("browser_click", ref=await a.ref("Add row", "click"))
        added = await a("browser_wait", text="Added")
        check("3 the browser opens a page, types and clicks", added["ok"] and SENT == ["Blue Lamp"], str(SENT))
        await a("browser_close")
        saved = (await a("record_stop"))["ok"]
        stored = b"".join(f.read_bytes() for f in RUN.glob("chopper.db*"))
        check("4 the steps are saved as a Chop, the home folder without the user's name", saved and b"{{chopper:home}}" in stored)
    SENT.clear()
    async with Agent() as a:  # a new process, as after a restart
        for value in ("Green Desk", "Red Chair"):
            await a("replay", slug="add-row", params={"customer": value})
        check("5 replayed twice with other values, no AI", SENT == ["Green Desk", "Red Chair"], str(SENT))
        LABEL[0] = "Customer name"
        stopped = await a("replay", slug="add-row", params={"customer": "White Shelf"})
        det = stopped["error"].get("details") or {}
        check("6 a changed page stops the replay", not stopped["ok"] and det.get("failed_step") == "s003" and len(SENT) == 2)
        req = (await a("repair_request", run_id=det["run_id"]))["data"]
        step = next(s for s in req["steps"] if s["step_key"] == req["failed_step"])
        step["inputs"]["ref"]["$element"].update(keyword="Customer name", path=req["error"]["details"]["candidates"][0])
        fixed = await a("repair_apply", run_id=det["run_id"], proposal={
            "failed_step": req["failed_step"], "diagnosis": "the field has a new name", "expected_effect": "it is found again", "risk": "low",
            "approval_needed": False, "why_minimal": "one name", "changes": [{"op": "replace", "step_key": req["failed_step"], "inputs": step["inputs"]}]})
        again = await a("replay", slug="add-row", params={"customer": "Oak Table"})
        check("7 repaired as version 2, which runs", fixed["ok"] and again["ok"] and again["data"]["version"] == 2 and SENT[2:] == ["White Shelf", "Oak Table"], str(SENT))


async def approvals():
    async with Agent() as a:
        for n, decision in (("8", "reject"), ("9", "approve")):
            f = RUN / f"{decision}.txt"
            f.write_text("x")
            asked = await a("run_command", argv=["cmd", "/c", "del", str(f)] if WINDOWS else ["rm", str(f)])
            tid = ((asked.get("error") or {}).get("details") or {}).get("task_id")
            listed = tid in [t["id"] for t in api("/api/tasks")["tasks"]]
            before = f.exists()
            if tid:
                api("/api/tasks/decide", {"id": tid, "decision": decision})
            told = await a("wait_for_user_tasks", timeout_s=15)
            check(f"{n} deleting a file waits for the user; {decision}", tid and listed and before and f.exists() == (decision == "reject") and told["ok"])


async def main():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], stdout=subprocess.DEVNULL, stderr=open(RUN / "app.log", "w"))
    try:
        await record_and_replay(f"http://127.0.0.1:{httpd.server_port}/")
        await approvals()
    finally:
        app.terminate()
        app.wait(15)
    await asyncio.sleep(2)
    left = [p.name() for p in psutil.Process().children(recursive=True)]
    check("10 nothing is left running", not left, str(left))
    print(f"\n{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    sys.exit(not all(CHECKS))


asyncio.run(main())
