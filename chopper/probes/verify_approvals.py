"""B10: commands, app launches and live-desktop sessions that need approval become the user's approve task.

Through the MCP tool layer with Mission Control as a subprocess (its /api/tasks and /api/tasks/decide are what the page
uses), scratch DB and logs under artifacts/. A deletion of a file this probe created is held until Approve, a Reject runs
nothing, both write audit_event rows; a slow approved command shows `running` and a second Approve does not run it twice;
launch_app of an installer and start_session(isolated=false) are held (both rejected: nothing installed, the live desktop
untouched); a recorded approved step makes each replay wait for the user. A headless page screenshots the card.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_approvals.py   (cwd = chopper/)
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

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_approvals")
RUN.mkdir(parents=True)
PORT = 8807
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_GUARD_APPROVE_TIMEOUT_S="60",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))
from playwright.async_api import async_playwright  # noqa: E402

from chopper.mcp.server import build_server  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond, info=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""))


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:300])
    return out


def task_id(out):
    return ((out.get("error") or {}).get("details") or {}).get("task_id")


def listed(tid):
    return next((t for t in api("GET", "/api/tasks")["tasks"] if t["id"] == tid), None)


async def until(cond, timeout=15):
    for _ in range(int(timeout / 0.25)):
        if v := cond():
            return v
        await asyncio.sleep(0.25)
    return None


async def decided(s, tid, decision):
    api("POST", "/api/tasks/decide", {"id": tid, "decision": decision})
    return (await call(s, "wait_for_user_tasks", task_ids=[tid], timeout_s=30))["data"]["tasks"][0]


def audits():
    with sqlite3.connect(RUN / "chopper.db") as db:
        return [(k, json.loads(d)) for k, d in db.execute("select kind, detail from audit_event order by at")]


async def main():
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    scratch = RUN / "scratch.txt"
    delete = ["cmd", "/c", "del", str(scratch)]
    sid = None
    try:
        await asyncio.sleep(2)
        # 1 the command is held with its target and impact; nothing ran
        scratch.write_text("probe", encoding="utf-8")
        out = await call(s, "run_command", argv=delete)
        tid = task_id(out)
        card = await until(lambda: listed(tid)) if tid else None
        check("1 a deletion is held: APPROVAL + task id, listed in Mission Control with command and risk, file kept",
              out["error"]["code"] == "APPROVAL" and card and card["kind"] == "approve"
              and str(scratch) in card["detail"].get("command", "") and card["detail"].get("risk") == "high"
              and scratch.exists(), card and card["detail"])
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1400, "height": 900})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.click("#nav-tasks")
            await page.wait_for_selector(f'.task[data-id="{tid}"]', timeout=10000)
            await page.screenshot(path=str(RUN / "approval_card.png"))
            await b.close()
        # 2 reject: nothing runs, audit row
        t = await decided(s, tid, "reject")
        check("2 Reject: state rejected, file kept, audit user_rejected with the command",
              t["state"] == "rejected" and scratch.exists()
              and any(k == "user_rejected" and d["task_id"] == tid and d["tool"] == "run_command" for k, d in audits()))
        # 3 approve: Chopper runs it once, result in the task, audit row
        tid = task_id(await call(s, "run_command", argv=delete))
        await until(lambda: listed(tid))
        t = await decided(s, tid, "approve")
        check("3 Approve: deleted, exit code in the task result, audit user_approved ok=true",
              t["state"] == "approved" and not scratch.exists() and t["result"]["data"]["exit_code"] == 0
              and any(k == "user_approved" and d["task_id"] == tid and d["ok"] for k, d in audits()))
        # 4 a slow approved command shows running; a second Approve does not run it twice
        count = RUN / "count.txt"
        slow = [sys.executable, "-c", "import sys,time; open(sys.argv[1],'a').write('x'); time.sleep(3)", str(count), "pip"]
        pol = (await call(s, "check_command_policy", argv=slow))["data"]["policy"]
        tid = task_id(await call(s, "run_command", argv=slow))
        await until(lambda: listed(tid))
        api("POST", "/api/tasks/decide", {"id": tid, "decision": "approve"})
        running = await until(lambda: (listed(tid) or {}).get("state") == "running", 5)
        api("POST", "/api/tasks/decide", {"id": tid, "decision": "approve"})
        t = (await call(s, "wait_for_user_tasks", task_ids=[tid], timeout_s=30))["data"]["tasks"][0]
        await asyncio.sleep(1.5)  # a second run would have appended by now
        check("4 slow command: needs approval, shows running, runs once despite a second Approve",
              pol["requires_approval"] and running and t["state"] == "approved"
              and count.read_text() == "x", count.exists() and count.read_text())
        # 5 launch_app of an installer on a hidden desktop is held under that desktop's screen
        sid = (await call(s, "start_session"))["data"]["session_id"]
        out = await call(s, "launch_app", session_id=sid, argv=["msiexec.exe", "/?"])
        tid = task_id(out)
        card = await until(lambda: listed(tid)) if tid else None
        t = await decided(s, tid, "reject") if tid else {}
        check("5 launch_app installer: held under the desktop's screen, rejected, nothing launched",
              card and card["screen"].startswith("desktop:Chopper_") and t.get("state") == "rejected"
              and not (await call(s, "list_windows", session_id=sid))["data"]["windows"])
        # 6 a live-desktop session is held; rejected, no session opened
        out = await call(s, "start_session", isolated=False)
        tid = task_id(out)
        card = await until(lambda: listed(tid)) if tid else None
        t = await decided(s, tid, "reject") if tid else {}
        live = [x for x in (await call(s, "list_sessions"))["data"]["sessions"] if x.get("session_id") != sid]
        check("6 start_session(isolated=false): held with target and impact, rejected, no session",
              card and "Default desktop" in card["detail"].get("target", "") and t.get("state") == "rejected" and not live)
        # 7 the agent's own flag is gone
        scratch.write_text("probe", encoding="utf-8")
        out = await call(s, "run_command", argv=delete, approved=True)
        check("7 run_command(approved=true) does not bypass the task: refused or held, file kept",
              not out["ok"] and scratch.exists(), out.get("error", {}).get("code"))
        if task_id(out):
            await decided(s, task_id(out), "reject")
        # 8 recorded approved step: each replay waits for the user
        scratch.write_text("probe", encoding="utf-8")
        await call(s, "record_start", slug="probe-approve", title="probe: approved step")
        tid = task_id(await call(s, "run_command", argv=delete))
        await until(lambda: listed(tid))
        await decided(s, tid, "approve")
        rec = await call(s, "record_stop")
        for decision, want_state, want_file in (("approve", "completed", False), ("reject", None, True)):
            scratch.write_text("probe", encoding="utf-8")
            replay = asyncio.create_task(call(s, "replay", slug="probe-approve"))
            card = await until(lambda: next((t for t in api("GET", "/api/tasks")["tasks"]
                                             if t["detail"].get("command", "").endswith(scratch.name)), None))
            if card:
                api("POST", "/api/tasks/decide", {"id": card["id"], "decision": decision})
            out = await replay
            state = out["data"]["state"] if out["ok"] else None
            check(f"8 replay of the recorded step waits for the user; {decision} -> "
                  f"{want_state or 'stopped'}, file {'kept' if want_file else 'deleted'}",
                  rec["ok"] and rec["data"]["steps"] == 1 and card and state == want_state
                  and scratch.exists() == want_file, state or out.get("error", {}).get("message"))
        check("9 no task left open", not api("GET", "/api/tasks")["tasks"])
    finally:
        if sid:
            await call(s, "end_session", session_id=sid)
        viewer.terminate()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
