"""B22: an approval lapses when the screen's fields or address changed between the ask and the user's Approve.

Through the MCP tool layer, scratch DB and logs, headless private Chromium on a local order page that records every POST
(its clock text ticks every 200 ms), the test app on a hidden desktop. The probe decides tasks in process.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_approval_lapse.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_approval_lapse")
RUN.mkdir(parents=True)
PORT = 8808
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true",
                  CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_GUARD_APPROVE_TIMEOUT_S="60", CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))
from playwright.async_api import async_playwright  # noqa: E402

from chopper.core import usertasks  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402

SENT: list[str] = []
ORDER = ("<title>order</title><p id=clock></p><script>setInterval(()=>clock.textContent='Now '+Date.now(),200)</script>"
         "<form method=post action=/sent><label>Amount <input name=amount aria-label='Amount'></label>"
         "<label><input type=checkbox name=express aria-label='Express'> Express</label>"
         "<button type=submit>Place order</button></form>")
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def _reply(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        self._reply(ORDER)

    def do_POST(self):
        SENT.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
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


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


async def notice_in_app(tid):
    """The Chopper app shows the lapse with an OK button; OK removes it."""
    listed = next((t for t in api("GET", "/api/tasks")["tasks"] if t["id"] == tid), None)
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        page = await b.new_page(viewport={"width": 1400, "height": 900})
        await page.goto(f"http://127.0.0.1:{PORT}/")
        await page.click("#nav-tasks")
        card = page.locator(f'.task[data-id="{tid}"]')
        await card.wait_for(timeout=10000)
        text = await card.inner_text()
        approve = await card.get_by_role("button", name="Approve").count()
        await page.screenshot(path=str(RUN / "lapsed_card.png"))
        await card.get_by_role("button", name="OK").click()
        await card.wait_for(state="detached", timeout=10000)
        await b.close()
    gone = all(t["id"] != tid for t in api("GET", "/api/tasks")["tasks"])
    print(f"card: {text!r}", flush=True)
    return listed and listed["state"] == "lapsed" and text.startswith("Not done") and "screen changed" in text \
        and not approve and gone


def task_id(out):
    return ((out.get("error") or {}).get("details") or {}).get("task_id")


async def decided(s, tid, *decisions):
    for d in decisions:
        usertasks.decide(tid, d)
        if d == "show":
            await asyncio.sleep(1.0)
    out = await call(s, "wait_for_user_tasks", task_ids=[tid], timeout_s=30)
    return out["data"]["tasks"][0]


async def ref(s, target, keyword, action=None):
    found = await call(s, "find_elements", target=target, keywords=[keyword])
    matches = [m for r in found["data"]["results"] for m in r["matches"] if not action or action in m["actions"]]
    return matches[0]["ref"] if matches else None


async def submitted(s, target):
    found = await call(s, "find_elements", target=target, keywords=["Status"])
    return any("submitted" in m["path"] for r in found["data"]["results"] for m in r["matches"])


async def order(s, url, amount):
    """Open the page, fill the amount, ask to place the order: returns the task id."""
    await call(s, "browser_navigate", url=url)
    b = {"surface": "browser"}
    await call(s, "browser_type", ref=await ref(s, b, "Amount", "type"), text=amount)
    return task_id(await call(s, "browser_click", ref=await ref(s, b, "Place order", "click")))


async def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/order"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    b = {"surface": "browser"}
    sid = None
    try:
        tid = await order(s, url, "100")
        await asyncio.sleep(1.0)  # the clock text ticks meanwhile
        t = await decided(s, tid, "approve")
        check("1 unchanged fields (only the page's clock ticked): Approve placed the order once",
              t["state"] == "approved" and SENT == ["amount=100"], f"{t['state']} {SENT}")

        tid = await order(s, url, "100")
        await call(s, "browser_type", ref=await ref(s, b, "Amount", "type"), text="900")
        t = await decided(s, tid, "approve")
        msg = json.dumps(t.get("result"))
        check("2 a field changed after the ask: the task lapsed, nothing sent, the agent is told to look again",
              t["state"] == "lapsed" and len(SENT) == 1 and "screen changed" in msg, f"{t['state']} {msg[:160]}")
        await asyncio.sleep(1.5)
        check("2b the Chopper app shows 'Not done: the screen changed' with OK, no Approve; OK removes it "
              "(lapsed_card.png)", await notice_in_app(tid))

        tid = await order(s, url, "100")
        await call(s, "browser_check", ref=await ref(s, b, "Express"), checked=True)
        t = await decided(s, tid, "approve")
        check("3 a ticked box lapses it", t["state"] == "lapsed" and len(SENT) == 1, t["state"])

        tid = await order(s, url, "100")
        await call(s, "browser_navigate", url=url + "?other=1")
        await call(s, "browser_type", ref=await ref(s, b, "Amount", "type"), text="100")
        t = await decided(s, tid, "approve")
        check("4 another page address lapses it (same field values)", t["state"] == "lapsed" and len(SENT) == 1,
              t["state"])

        tid = await order(s, url, "100")
        usertasks.decide(tid, "show")
        await asyncio.sleep(1.0)
        await call(s, "browser_type", ref=await ref(s, b, "Amount", "type"), text="250")
        t = await decided(s, tid, "approve")
        check("5 after Review in browser the user's own Approve covers what they see: placed with 250",
              t["state"] == "approved" and SENT[-1:] == ["amount=250"], f"{t['state']} {SENT}")

        sid = (await call(s, "start_session"))["data"]["session_id"]
        win = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp"]))["data"]["window"]
        hwnd = win["hwnd"]
        d = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
        await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, d, "Customer name", "value")},
                   value="Lapse Test")
        submit = await ref(s, d, "Submit order")
        expect = {"query": {"name": "Status: order submitted"}, "exists": True}  # the test app's label without express
        tid = task_id(await call(s, "invoke", session_id=sid, hwnd=hwnd, query={"ref": submit}, expect=expect))
        await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, d, "City", "value")},
                   value="Elsewhere")
        t = await decided(s, tid, "approve")
        check("6 desktop: a field changed in the app window lapses it; the form was not submitted",
              t["state"] == "lapsed" and not await submitted(s, d), t["state"])
        tid = task_id(await call(s, "invoke", session_id=sid, hwnd=hwnd, query={"ref": submit}, expect=expect))
        t = await decided(s, tid, "approve")
        check("7 desktop: unchanged, Approve submitted it", t["state"] == "approved" and await submitted(s, d),
              t["state"])

        rows = sqlite3.connect(RUN / "chopper.db").execute(
            "select kind, count(*) from audit_event where kind like 'user_%' group by kind").fetchall()
        check("8 audit: lapsed and approved decisions written", dict(rows).get("user_lapsed") == 4
              and dict(rows).get("user_approved") == 3, str(rows))
        check("9 no task left open", not usertasks.open_tasks())
    finally:
        if sid:
            await call(s, "end_session", session_id=sid)
        await call(s, "browser_close")
        server.shutdown()
        viewer.terminate()
    print(f"\n{sum(ok for _, ok in CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return all(ok for _, ok in CHECKS)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
