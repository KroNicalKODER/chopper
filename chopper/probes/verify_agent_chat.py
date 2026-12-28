"""B18: the hosted agent in Mission Control's chat pane. Viewer as a subprocess on a scratch DB.

Stub adapter (no model, free): the chat endpoint refuses a missing X-Chopper header, a non-JSON body, a foreign Host,
and a cross-origin page; a message typed in the page gets the stub's reply.
--live (the real agent CLI, headless, costs usage): a test-app Chop is recorded, chaos renames its field, and the agent is
asked in the chat to replay and repair it. Passes only if the DB then holds a verified v2 made by a repair, with an
agent_assist row from the agent-cli adapter.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_agent_chat.py [--live]   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

LIVE = "--live" in sys.argv
RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_agent_chat")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_LOGS_DIR"] = str(RUN / "logs")  # own chats, frames and events: never the user's logs/chats
os.environ["CHOPPER_VIEWER_PORT"] = PORT = os.environ.get("CHOPPER_VIEWER_PORT", "8798")
os.environ["CHOPPER_AGENT_ADAPTER"] = "agent-cli" if LIVE else "stub"
VIEWER = f"http://127.0.0.1:{PORT}"

os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
from playwright.async_api import async_playwright  # noqa: E402

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.testapp.__main__ import DEFAULT_CONFIG  # noqa: E402

CONFIG = RUN / "form.json"
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def request(method, path, body=None, headers=None, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", int(PORT), timeout=10)
    hdrs = {"Host": host or f"127.0.0.1:{PORT}", **(headers or {})}
    conn.request(method, path, body=body, headers=hdrs)
    r = conn.getresponse()
    return r.status, json.loads(r.read() or b"{}")


JSON_HDRS = {"Content-Type": "application/json", "X-Chopper": "1"}


def gates():
    msg = json.dumps({"message": "hello"})
    check("POST without X-Chopper refused", request("POST", "/api/chat", msg, {"Content-Type": "application/json"})[0] == 403)
    check("text/plain POST refused (no form posts)",
          request("POST", "/api/chat", msg, {"Content-Type": "text/plain", "X-Chopper": "1"})[0] == 403)
    check("foreign Host refused (DNS rebinding)", request("GET", "/api/chat", host="evil.example:80")[0] == 403
          and request("POST", "/api/chat", msg, JSON_HDRS, host=f"evil.example:{PORT}")[0] == 403)


async def stub_chat(page):
    await page.fill("#chatin", "record a chop please")
    await page.press("#chatin", "Enter")
    await page.wait_for_selector("text=stub agent received: record a chop please", timeout=10000)
    status, chat = request("GET", "/api/chat")
    kinds = [e["kind"] for e in chat["events"]]
    check("page chat round trip through the stub adapter", status == 200 and chat["agent"] == "stub"
          and kinds[:3] == ["user", "text", "done"])
    blocked = await page.evaluate("""async () => {
        try { const r = await fetch('http://localhost:%s/api/chat', {method: 'POST', headers: {'Content-Type':
              'application/json', 'X-Chopper': '1'}, body: '{"message":"from another origin"}'}); return r.status; }
        catch (e) { return 'blocked'; } }""" % PORT)
    check("cross-origin fetch with the header is blocked by the browser", blocked == "blocked")
    check("cross-origin message never reached the agent",
          not any("another origin" in e["text"] for e in request("GET", "/api/chat")[1]["events"]))
    await page.click("#nav-packs")
    await page.wait_for_selector(".pack[data-pack='job-apply']")
    titles = await page.eval_on_selector_all(".pack .name", "els => els.map(e => e.textContent)")
    jobs = page.locator(".pack[data-pack='job-apply']")
    await jobs.locator("button.use").click()
    await jobs.locator("input[name='role']").fill("backend engineer python")
    await page.screenshot(path=str(RUN / "packs_form.png"))
    await jobs.locator("button[type=submit]").click()
    await page.wait_for_selector("text=Sent to the chat agent.", timeout=5000)
    await page.wait_for_selector("text=stub agent received: Use the task pack", timeout=10000)
    sent = [e["text"] for e in request("GET", "/api/chat")[1]["events"] if e["kind"] == "user"][-1]
    check(f"Packs view lists the built-in packs ({titles})", len(titles) >= 3 and any("Apply to jobs" in t for t in titles))
    check("Use this pack + Start sends the pack and its inputs (defaults filled) to the chat agent",
          'task pack "job-apply"' in sent and "role: backend engineer python" in sent and "location: India" in sent)


async def record_chop():
    CONFIG.write_text(DEFAULT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    s = build_server()

    async def call(name, **args):
        return json.loads((await s.call_tool(name, args)).content[0].text)
    await call("record_start", slug="demo-form", title="fill the order form")
    sid = (await call("start_session"))["data"]["session_id"]
    hwnd = (await call("launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", "--config",
                                                           str(CONFIG)]))["data"]["window"]["hwnd"]
    t = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
    found = await call("find_elements", target=t, keywords=["Customer name"])
    ref = next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if "value" in m["actions"])
    await call("set_value", session_id=sid, hwnd=hwnd, query={"ref": ref}, value="Agent Demo")
    await call("end_session", session_id=sid)
    rec = await call("record_stop")
    check("recorded demo-form v1", rec["ok"] and rec["data"]["version"] == 1)
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    cfg["chaos"] = True
    CONFIG.write_text(json.dumps(cfg), encoding="utf-8")


async def live_chat(page):
    await record_chop()
    await page.fill("#chatin", "Replay the Chop 'demo-form'. If it fails, repair it with repair_request and repair_apply "
                    "using the smallest change (do not pass user_approved), then tell me in two sentences what changed.")
    await page.press("#chatin", "Enter")
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        await asyncio.sleep(3)
        chat = request("GET", "/api/chat")[1]
        if not chat["busy"] and any(e["kind"] in ("done", "error") for e in chat["events"]):
            break
    events = request("GET", "/api/chat")[1]["events"]
    (RUN / "chat_events.json").write_text(json.dumps(events, indent=2), encoding="utf-8")
    tools = [e["tool"] for e in events if e["kind"] == "tool_call"]
    done = next((e for e in events if e["kind"] == "done"), None)
    print("agent tools:", tools, "| done:", done and done["data"], "|", done and done["text"][:300])
    check("agent called replay, repair_request and repair_apply",
          {"replay", "repair_request", "repair_apply"} <= set(tools))
    with sqlite3.connect(RUN / "chopper.db") as db:
        versions = db.execute("SELECT v.version, v.status, v.created_by FROM chop_version v JOIN chop c ON c.id = "
                              "v.chop_id WHERE c.slug='demo-form' ORDER BY v.version").fetchall()
        assists = db.execute("SELECT agent, kind FROM agent_assist").fetchall()
    check("DB: v2 verified, created by repair", (2, "verified", "repair") in versions)
    check("DB: agent_assist row from agent-cli", ("agent-cli", "propose_repair") in assists)
    check("agent finished without error", done is not None and done["ok"]
          and not any(e["kind"] == "error" for e in events))
    await page.wait_for_timeout(2000)
    await page.screenshot(path=str(RUN / "mission_control_agent_repair.png"))


async def main():
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    try:
        for _ in range(60):
            try:
                request("GET", "/api/desktops")
                break
            except OSError:
                await asyncio.sleep(0.25)
        gates()
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="msedge")
            page = await b.new_page(viewport={"width": 1600, "height": 1100})
            await page.goto(VIEWER)
            await (live_chat(page) if LIVE else stub_chat(page))
            await b.close()
    finally:
        request("POST", "/api/chat/stop", "{}", JSON_HDRS)  # ends the agent and its MCP server's sessions
        viewer.terminate()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
