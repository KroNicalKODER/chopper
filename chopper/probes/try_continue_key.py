"""With the user at the computer, no AI: Calculator counts up on the live screen, the user moves the mouse (it pauses), then presses
Ctrl+Shift+Space (it goes on). The script approves opening the live session for them, nothing else.
Run: .\\.venv\\Scripts\\python.exe probes\\try_continue_key.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_try_continue_key")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8861")

from chopper.core import usertasks  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.desktop import session as sessions  # noqa: E402

import win32con  # noqa: E402
import win32gui  # noqa: E402

CHECKS = []


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


async def main():
    s, sid, hwnd = build_server(), None, None

    async def call(name, **args):
        return json.loads((await s.call_tool(name, args)).content[0].text)

    async def press(button):
        return await call("invoke", session_id=sid, hwnd=hwnd, query={"automation_id": button},
                          expect={"query": {"automation_id": "CalculatorResults"}, "exists": True}, settle_s=0.1)
    try:
        tid = (await call("start_session", isolated=False, reason="try the continue keys"))["error"]["details"]["task_id"]
        usertasks.decide(tid, "approve")
        t = (await call("wait_for_user_tasks", task_ids=[tid], timeout_s=30))["data"]["tasks"][0]
        sid = t["result"]["data"]["session_id"]
        hwnd = (await call("launch_app", session_id=sid, argv=["calc.exe"]))["data"]["window"]["hwnd"]
        for _ in range(40):  # its buttons come a moment after its window
            if (await press("clearButton"))["ok"]:
                break
            await asyncio.sleep(0.25)
        print("counting, move the mouse now", flush=True)
        out, n, end = {}, 0, time.time() + 60
        while time.time() < end:
            out = await press(("num1Button", "plusButton")[n % 2])
            if not out["ok"]:
                break
            n += 1
            await asyncio.sleep(0.4)
        err = out.get("error") or {}
        tid = (err.get("details") or {}).get("task_id")
        check("1 your mouse paused it", tid, f"after {n} buttons; {err.get('message')}")
        if not tid:
            return
        more = await press("num1Button")
        check("2 a further try makes no second question", (more["error"]["details"] or {}).get("task_id") == tid)
        asked = time.time()
        t = (await call("wait_for_user_tasks", task_ids=[tid], timeout_s=60))["data"]["tasks"][0]
        check("3 your keys continued it and the waiting button was pressed", t["state"] == "approved" and t["result"]["ok"],
              f"{t['state']}, {time.time() - asked:.1f} s after the pause")
        if t["state"] == "approved":
            n += 1
            went_on = []
            for _ in range(8):
                went_on.append((await press(("num1Button", "plusButton")[n % 2]))["ok"])
                n += 1
                await asyncio.sleep(0.4)
            check("4 it went on counting (a later False: the mouse moved again)", all(went_on[:3]), str(went_on))
    finally:
        if hwnd:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        if sid:
            sessions.end_session(sid)
        print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed")


asyncio.run(main())
sys.stdout.flush()
os._exit(0 if len(CHECKS) == 4 and all(CHECKS) else 1)
