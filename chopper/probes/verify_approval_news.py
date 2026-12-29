"""The agent learns the user's answer without asking for it, and the app says when it has not (found live 2026-12-27: an
approval given 18 s after the question was never picked up, and the agent went on saying it waits).
MCP tool layer in this process, the Chopper app as a subprocess on a scratch DB. No model.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_approval_news.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_approval_news")
RUN.mkdir(parents=True)
PORT = 8839
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_VAULT_DB=str(RUN / "vault.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_TASKS_OPEN_VIEWER="false")
from playwright.async_api import async_playwright  # noqa: E402

from chopper.core import usertasks  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402

CHECKS: list[bool] = []


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info and not cond else ""), flush=True)


async def call(s, name, **kw):
    return json.loads((await s.call_tool(name, kw)).content[0].text)


async def hold(s, name):
    f = RUN / name
    f.write_text("x")
    return f, await call(s, "run_command", argv=[*(["cmd", "/c", "del"] if sys.platform == "win32" else ["rm"]), str(f)])


async def main():
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 900})
            for _ in range(60):
                try:
                    await page.goto(f"http://127.0.0.1:{PORT}/")
                    break
                except Exception:
                    await asyncio.sleep(0.25)
            # two chats: a single stand-in agent takes every task for its own and would be told by the app
            await page.evaluate("""async()=>{for(let i=0;i<2;i++)await fetch('/api/chat/new',{method:'POST',
                headers:{'Content-Type':'application/json','X-Chopper':'1'},body:'{}'})}""")
            await page.click("#nav-tasks")

            async def press(label):
                await page.locator(f"#otherlist button:has-text('{label}')").first.click(timeout=10000)

            f, held = await hold(s, "a.txt")
            check("1 the question itself says to wait and not to stop", "do not end your turn" in held["error"]["details"]["next"], held)
            still = await call(s, "wait_for_user_tasks", timeout_s=0.2)
            check("2 a wait that times out says to wait again", "again" in still["data"].get("next", ""), still)
            await press("Approve")
            await page.wait_for_selector("#untold .task", timeout=10000)
            said = await page.inner_text("#untold")
            await page.screenshot(path=str(RUN / "not_picked_up.png"))
            check("3 the app says the answer is saved and the agent has not picked it up", "Approved" in said and "continue" in said, said)
            out = await call(s, "list_packs")
            got = out.get("user_answered") or [{}]
            check("4 the agent's next Chopper call of any kind brings the approval", got[0].get("state") == "approved"
                  and got[0]["result"]["ok"] and not f.exists(), out.get("user_answered"))
            await page.wait_for_function("!document.querySelector('#untold .task')", timeout=10000)
            again = await call(s, "list_packs")
            waited = await call(s, "wait_for_user_tasks", timeout_s=0.2)
            check("5 it is told once, and the app's note is gone", "user_answered" not in again
                  and all(t["state"] == "approved" for t in waited["data"]["tasks"]))

            f, held = await hold(s, "b.txt")
            await press("Reject")
            await page.wait_for_selector("#untold .task", timeout=10000)
            out = await call(s, "find_elements", target={"surface": "browser"}, keywords=["x"])
            check("6 a no arrives too, also with a call that fails", not out["ok"] and out["user_answered"][0]["state"] == "rejected" and f.exists(), out)

            f, held = await hold(s, "c.txt")
            wait = asyncio.create_task(asyncio.to_thread(usertasks.wait, None, 20))
            await asyncio.sleep(0.5)
            t0 = time.monotonic()
            await press("Approve")
            done = await wait
            out = await call(s, "list_packs")
            check("7 an agent that waits is told at once, and not a second time", any(t.state == "approved" and t.id == held["error"]["details"]["task_id"] for t in done)
                  and time.monotonic() - t0 < 5 and "user_answered" not in out)
            await call(s, "record_start", slug="n", title="n")
            f, held = await hold(s, "d.txt")
            await press("Approve")
            await page.wait_for_selector("#untold .task", timeout=10000)
            out = await call(s, "run_command", argv=[sys.executable, "-c", "print(1)"])
            stop = await call(s, "record_stop")
            check("8 the news is no part of a recorded step", "user_answered" in out and "user_answered" not in json.dumps(stop) and stop["ok"], stop)
            await b.close()
    finally:
        viewer.terminate()
        viewer.wait(10)
    print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return 0 if all(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
