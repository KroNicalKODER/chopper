"""Closing a window with unsaved work: the question is named at once, its Save button saves. The privacy model starts without
the big unused libraries. A copy of the classic Notepad on a hidden desktop.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_close_question.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_close_question")
(RUN / "notepad" / "en-US").mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8855")
SYSTEM = Path(os.environ["SystemRoot"]) / "System32"
shutil.copy2(SYSTEM / "notepad.exe", RUN / "notepad")
shutil.copy2(SYSTEM / "en-US" / "notepad.exe.mui", RUN / "notepad" / "en-US")
FILE = RUN / "note.txt"
FILE.write_text("old", encoding="utf-8")

from chopper.core.redaction import get_redactor  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402

CHECKS = []


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


async def main():
    s = build_server()

    async def call(tool, **args):
        return json.loads((await s.call_tool(tool, args)).content[0].text)

    t0 = time.perf_counter()
    hidden = get_redactor().redact("Mia Example lives in Berlin")
    check(f"1 names are hidden, torch and transformers are not loaded ({time.perf_counter() - t0:.1f} s)",
          "Mia" not in hidden and "Berlin" not in hidden and not sys.modules.get("torch") and not sys.modules.get("transformers"))
    sid = (await call("start_session"))["data"]["session_id"]
    try:
        async def ref(hwnd, word):
            found = await call("find_elements", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd}, keywords=[word])
            return {"ref": found["data"]["results"][0]["matches"][0]["ref"]}

        async def edited(text):
            app = await call("launch_app", session_id=sid, argv=[str(RUN / "notepad" / "notepad.exe"), str(FILE)])
            hwnd = app["data"]["window"]["hwnd"]
            if text:
                await call("set_value", session_id=sid, hwnd=hwnd, query=await ref(hwnd, "Text Editor"), value=text)
            return hwnd
        out = await call("close_window", session_id=sid, hwnd=await edited(""))
        check("2 a window without changes just closes", out["ok"] and out["data"]["closed"])
        hwnd = await edited("new")
        t0 = time.perf_counter()
        out = await call("close_window", session_id=sid, hwnd=hwnd)
        took = time.perf_counter() - t0
        check(f"3 with unsaved work the question is named at once ({took:.1f} s)", not out["ok"] and took < 2
              and out["error"]["details"].get("question_hwnd"))
        question = out["error"]["details"]["question_hwnd"]
        await call("invoke", session_id=sid, hwnd=question, query=await ref(question, "Save"), expect={"title_contains": ""})
        await asyncio.sleep(0.5)
        check("4 Save in the question saves the file", FILE.read_text(encoding="utf-8") == "new")
    finally:
        await call("end_session", session_id=sid)
    print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return len(CHECKS) == 4 and all(CHECKS)


ok = asyncio.run(main())
sys.stdout.flush()
os._exit(0 if ok else 1)
