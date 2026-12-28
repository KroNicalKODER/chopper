"""The Calculator task of alekseialeinikov.com's Skydive test (macOS, 2026-12-22): subtract the VAT from 1,475.60, about 10 s from
the moment Calculator opened to 1,240 on its display. Windows opens Calculator only on the live screen, so run this only when the
user said yes and leaves mouse and keyboard alone. The script approves one thing for them: opening the live session.
Costs usage. Run: .\\.venv\\Scripts\\python.exe probes\\bench_calculator.py   (cwd = chopper/; CHOPPER_AGENT_MODEL picks the model)
"""
import os
import sys
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_calculator")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8861",
                  CHOPPER_VIEWER_LOCK="false")

import psutil  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402
from bench_agent import about, show_app, turn  # noqa: E402
from pywinauto import Desktop  # noqa: E402

from chopper.agent.cli_agent import CliAgentAdapter  # noqa: E402
from chopper.core import usertasks  # noqa: E402
from chopper.core.settings import agent_settings  # noqa: E402


def frames():
    found = []
    win32gui.EnumWindows(lambda h, _: found.append(h) if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h) == "Calculator"
                         and win32gui.GetClassName(h) == "ApplicationFrameWindow" else None, None)
    return found


if frames() or any(p.info["name"] == "CalculatorApp.exe" for p in psutil.process_iter(["name"])):
    sys.exit("Calculator is already open; close it first (this run closes only the one it opened)")

seen = {}
stop = threading.Event()


def watch():
    """Approves the live session once, and notes when Calculator opened and when its display first showed the answer."""
    import pythoncom
    pythoncom.CoInitialize()
    while not stop.is_set():
        for t in usertasks.all_tasks():
            if "approved" not in seen and t.kind == "approve" and t.state == "pending" and "your live screen" in t.reason:
                seen["approved"] = time.time()
                usertasks.decide(t.id, "approve")
        if "opened" not in seen and frames():
            seen["opened"] = time.time()
        if "opened" in seen:
            try:
                box = Desktop(backend="uia").window(handle=frames()[0]).child_window(auto_id="CalculatorResults")
                seen["display"] = box.wrapper_object().window_text()
                if seen["display"].endswith(" 1,240"):
                    seen.setdefault("answer", time.time())
            except Exception:  # still loading, or closed
                pass
        time.sleep(0.1)


close_app = show_app()
agent = CliAgentAdapter(fast=True)
watcher = threading.Thread(target=watch, daemon=True)
try:
    turn(agent, "Call list_packs once, then say ready.")
    watcher.start()
    start, events = turn(agent, "Subtract the VAT (235.60) from 1,475.60 in Calculator. I am at the computer and will approve the "
                         "live screen.")
    end = time.time()
finally:
    agent.stop()
    stop.set()
    watcher.join(5)
    close_app()
    for h in frames():
        win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
(RUN / "events.txt").write_text("\n".join(f"{e.kind} {e.tool or ''} {e.text or ''} {e.data}" for e in events), encoding="utf-8")
right = "answer" in seen
print(f"calculator: {'1,240 on the display' if right else 'WRONG, last display ' + repr(seen.get('display'))}, "
      + (f"{seen['answer'] - seen['opened']:.1f} s after Calculator opened, {seen['answer'] - start:.1f} s after the message, " if right else "")
      + f"{end - start:.1f} s to the agent's last word, model {agent_settings().model}, {about(events)}")
sys.stdout.flush()
os._exit(0 if right else 1)
