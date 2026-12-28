"""Filling spreadsheet cells on a hidden desktop: what the tool reports is what Excel saves. Needs Excel; its own copy, the
user's workbooks are not touched. No AI.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_excel_cells.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sys
import time
import winreg
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_excel_cells")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_ARTIFACTS_DIR=str(RUN / "files"), CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_VIEWER_PORT="8867")

from bench_agent import show_app  # noqa: E402

from chopper.mcp.server import build_server  # noqa: E402

EXCEL = winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\excel.exe")
FILE = RUN / "sheet.csv"
FILE.write_text("name,amount\r\nolder entry,1\r\n", encoding="utf-8-sig", newline="")
CHECKS = []


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


async def main():
    s, sid = build_server(), None

    async def call(name, **args):
        return json.loads((await s.call_tool(name, args)).content[0].text)
    try:
        sid = (await call("start_session"))["data"]["session_id"]
        hwnd = (await call("launch_app", session_id=sid, argv=[EXCEL, "/x", str(FILE)]))["data"]["window"]["hwnd"]
        await asyncio.sleep(3)

        async def fill(cell, value):
            return await call("set_value", session_id=sid, hwnd=hwnd, query={"automation_id": cell}, value=value)
        t0 = time.time()
        one = await fill("A3", "株式会社あおぞら文具")
        took = time.time() - t0
        check("1 Japanese text is entered", one["ok"] and one["data"]["value"] == "株式会社あおぞら文具", f"{took:.1f} s, {one['data'] or one['error']}")
        num = await fill("B3", "13500")
        check("2 a number", num["ok"] and num["data"]["value"] == "13500", num["data"] or num["error"])
        over = await fill("B2", "2")
        check("3 an existing entry is replaced", over["ok"] and over["data"]["value"] == "2", over["data"] or over["error"])
        short = await fill("A4", "older")
        check("4 Excel's suggested ending is not taken", short["ok"] and short["data"]["value"] == "older", short["data"] or short["error"])
        seven = await fill("B4", "007")
        check("5 an entry Excel changes is reported as it is", seven["ok"] and seven["data"]["value"] == "7" and seven["data"].get("note"))
        none = await fill("A2", "")
        check("6 an empty value clears the cell", none["ok"] and none["data"]["value"] == "", none["data"] or none["error"])
        save = await call("invoke", session_id=sid, hwnd=hwnd, query={"automation_id": "FileSave"},
                          expect={"query": {"automation_id": "A1"}, "exists": True})
        for _ in range(10):
            box = [w for w in (await call("list_windows", session_id=sid))["data"]["windows"] if w["class"] == "NUIDialog"]
            if box:
                await call("invoke", session_id=sid, hwnd=box[0]["hwnd"], query={"name": "Yes", "control_type": "Button"},
                           expect={"query": {"name": "Yes"}, "exists": True})
                break
            await asyncio.sleep(0.3)
        await asyncio.sleep(1.5)
        raw = FILE.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("mbcs", "replace")
        check("7 the saved file holds exactly that", text.split() == ["name,amount", ",2", "株式会社あおぞら文具,13500", "older,7"],
              f"save {save['ok']}, {text!r}")

        async def ref(window, word, role):
            for _ in range(15):
                found = await call("find_elements", target={"surface": "desktop", "session_id": sid, "hwnd": window}, keywords=[word])
                for r in (found["data"] or {}).get("results", []):
                    for m in r["matches"]:
                        if m["path"].rsplit(" > ", 1)[-1].startswith(role):
                            return m["ref"]
                await asyncio.sleep(0.3)
            raise SystemExit(f"{word} ({role}) not found")

        async def step(tool, window, word, role):
            return await call(tool, session_id=sid, hwnd=window, query={"ref": await ref(window, word, role)},
                              expect={"query": {"name": word}, "exists": True}, settle_s=0.3)
        await step("invoke", hwnd, "File Tab", "Button")
        await step("select_item", hwnd, "Save As", "ListItem")
        await step("invoke", hwnd, "Browse", "Button")
        for _ in range(20):
            box = [w for w in (await call("list_windows", session_id=sid))["data"]["windows"] if w["class"] == "#32770"]
            if box:
                break
            await asyncio.sleep(0.3)
        kinds, new = box[0]["hwnd"], RUN / "new.txt"
        combo = {"ref": await ref(kinds, "Save as type", "ComboBox")}
        wrong = await call("set_value", session_id=sid, hwnd=kinds, query=combo, value="No such type")
        check("8 a type the list does not have is refused", not wrong["ok"], (wrong["error"] or {}).get("message"))
        await call("set_value", session_id=sid, hwnd=kinds, query=combo, value="Excel Workbook (*.xlsx)")
        combo, name = {"ref": await ref(kinds, "Save as type", "ComboBox")}, {"ref": await ref(kinds, "File name", "Edit")}
        await call("invoke", session_id=sid, hwnd=kinds, query=combo, msaa_fallback=True,  # opens the list, as an agent may do first
                   expect={"query": {"name": "Unicode Text (*.txt)"}, "exists": True})
        kind = await call("set_value", session_id=sid, hwnd=kinds, query=combo, value="Unicode Text (*.txt)")
        moved = await call("set_value", session_id=sid, hwnd=kinds, query=name, value=str(new))  # the type rebuilt the dialog
        check("9 a field whose place in the dialog changed is still found", moved["ok"], moved["error"])
        new = RUN / "other.txt"
        other = await call("set_control_text", session_id=sid, hwnd=kinds, query=name, text=str(new))
        gone = await call("invoke", session_id=sid, hwnd=kinds, query={"ref": await ref(kinds, "Save", "Button")},
                          expect={"query": {"name": "Save", "control_type": "Button"}, "exists": False}, settle_s=3)
        check("10 Save closes the dialog and is reported as done", gone["ok"], gone["error"])
        for _ in range(10):
            box = [w for w in (await call("list_windows", session_id=sid))["data"]["windows"] if w["class"] == "NUIDialog"]
            if box:
                await step("invoke", box[0]["hwnd"], "Yes", "Button")
            if new.exists() and new.stat().st_size:
                break
            await asyncio.sleep(0.4)
        raw = new.read_bytes() if new.exists() else b""
        check("11 the type chosen in the list and the last name are what Excel saves", kind["ok"] and other["ok"] and raw[:2] == b"\xff\xfe" and "株式会社あおぞら文具\t13500"
              in raw.decode("utf-16", "replace"), f"{kind['data'] or kind['error']} {raw[:20]!r}")
    finally:
        if sid:
            await call("end_session", session_id=sid)
        print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")


close_app = show_app()
asyncio.run(main())
close_app()
sys.stdout.flush()
os._exit(0 if len(CHECKS) == 11 and all(CHECKS) else 1)
