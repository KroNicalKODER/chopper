"""Bugs of the kinds the Skydive comparison brought up, looked for elsewhere (2026-12-28): a time limit that leaves programs running, one
question asked three times, a file name taken for a pattern, ordinary names hidden as secrets. No AI, no window.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_small_traps.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_small_traps")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_ARTIFACTS_DIR=str(RUN / "files"), CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8875")

import psutil  # noqa: E402

from chopper.core import usertasks  # noqa: E402
from chopper.core.redaction import get_redactor  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from made_up import made_up  # noqa: E402

CHECKS = []


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


async def main():
    s = build_server()

    async def call(tool, **args):
        return json.loads((await s.call_tool(tool, args)).content[0].text)
    await call("run_command", argv=["cmd", "/c", "echo", "ready"])  # loads the privacy model
    t0 = time.time()
    slow = await call("run_command", argv=["cmd", "/c", "ping -n 30 127.0.0.1"], timeout=2)
    left = [p for p in psutil.process_iter(["name", "cmdline"]) if p.info["name"] == "PING.EXE" and "30" in (p.info["cmdline"] or [])]
    check("1 a time limit ends the command and what it started", slow["error"]["code"] == "TIMEOUT" and time.time() - t0 < 5 and not left,
          f"{time.time() - t0:.1f} s")
    target = RUN / "keep.txt"
    target.write_text("x")
    ids = {(await call("run_command", argv=["cmd", "/c", "del", str(target)]))["error"]["details"]["task_id"] for _ in range(3)}
    check("2 the same request three times is one question", len(ids) == 1 and len(usertasks.open_tasks()) == 1)
    other = (await call("run_command", argv=["cmd", "/c", "del", str(RUN / "b.txt")]))["error"]["details"]["task_id"]
    check("3 another request is another question", other not in ids)
    usertasks.decide(ids.copy().pop(), "reject")
    await call("wait_for_user_tasks", task_ids=list(ids), timeout_s=10)
    again = (await call("run_command", argv=["cmd", "/c", "del", str(target)]))["error"]["details"]["task_id"]
    check("4 after an answer it is asked anew, nothing was deleted", again not in ids and target.exists())
    (RUN / "report[1].csv").write_text("x")
    named = await call("wait_for_file", pattern=str(RUN / "report[1].csv"), timeout=3)
    globbed = await call("wait_for_file", pattern=str(RUN / "report*.csv"), timeout=3)
    await call("wait_for_file", pattern=str(RUN / "nowhere" / "a.csv"), timeout=0.2)
    check("5 a name with brackets is found, patterns still work, no folder is made", named["ok"] and globbed["ok"] and not (RUN / "nowhere").exists())
    hide = get_redactor().redact
    plain = ["経費_2026-12.csv", "D:\\work\\経費\\経費_2026-12.csv", "photo_2026-12-28.heic", "Invoice INV-2026-10-0042", "https://shop.example/s?k=Logitech+MX+Master+9X+mouse", "https://shop.example/find?q=MX%20Master%209X%3Arelevance&text=MX%20Master%209X",
             "City,2025,2026\nCologne,1273000,1689000\nBerlin,2210450,1984300", "Excel Workbook (*.xlsx)"]
    check("6 ordinary names stay readable", [t for t in plain if hide(t) != t] == [], [hide(t) for t in plain])
    # made up here; shaped like real ones
    licence = "-".join(made_up(5, f"licence {i}").upper() for i in range(4))
    secret = ["key ghp_" + made_up(36, "github"), "license " + licence, "token_" + made_up(16, "token"), "経費_" + made_up(18, "file"),
              "Name,Phone,Total\nLee,1689000,12", "call 0221 4710815"]
    check("7 secrets are still hidden", all(hide(t) != t for t in secret), [hide(t) for t in secret])
    for t in usertasks.open_tasks():
        usertasks.cancel(t.id)


asyncio.run(main())
print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
sys.stdout.flush()
os._exit(0 if len(CHECKS) == 7 and all(CHECKS) else 1)
