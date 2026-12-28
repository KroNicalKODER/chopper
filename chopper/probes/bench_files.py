"""The nine-file task from alekseialeinikov.com's Skydive test (macOS, 2026-12-22, about 18 s, 9 of 9), with the file names and
sizes of its screenshot and its own sentence, "the open Finder window" being a folder here. Timed like there: from sending the
request, with the chat already open, to the last change in the folder. Then the same commands as a Chop, without AI. Costs usage.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_files.py   (cwd = chopper/; CHOPPER_AGENT_MODEL picks the model)
"""
import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_files")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8857")
FOLDER = RUN / "Files"
KINDS = {"Invoices": ("invoice", ".pdf", 20), "Notes": ("notes", ".txt", 18), "Photos": ("photo", ".jpg", 18)}
WANT = sorted(f"{folder}/{name}-0{i}{end}" for folder, (name, end, _) in KINDS.items() for i in (1, 2, 3))

from bench_agent import about, show_app, turn  # noqa: E402

from chopper.agent.cli_agent import CliAgentAdapter  # noqa: E402
from chopper.core.settings import agent_settings  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402


def fill():
    shutil.rmtree(FOLDER, ignore_errors=True)
    FOLDER.mkdir()
    for name, end, size in KINDS.values():
        for i in (1, 2, 3):
            (FOLDER / f"{name}-0{i}{end}").write_bytes(f"{name} {i}".ljust(size).encode())


def there():
    return sorted(p.relative_to(FOLDER).as_posix() for p in FOLDER.rglob("*") if p.is_file())


def last_change():
    return max(p.stat().st_mtime for p in (FOLDER, *(d for d in FOLDER.iterdir() if d.is_dir())))


async def again(commands):
    """The commands the agent used, recorded and replayed."""
    s = build_server()

    async def call(tool, **args):
        return json.loads((await s.call_tool(tool, args)).content[0].text)
    fill()
    await call("record_start", slug="sort-files", title="Sort the files")
    for c in commands:
        await call("run_command", **c)
    await call("record_stop")
    times = []
    for _ in range(3):
        fill()
        t0 = time.time()
        out = await call("replay", slug="sort-files")
        times.append(round(time.time() - t0, 1))
        if not out["ok"] or there() != WANT:
            return f"repeat failed: {out['error']}, {there()}"
    return f"repeats without AI: {times} s, 9 of 9 each time"


fill()
close_app = show_app()
agent = CliAgentAdapter(fast=True)
try:
    turn(agent, "Call list_packs once, then say ready.")
    start, events = turn(agent, f'In the folder "{FOLDER}", create three folders named Invoices, Photos and Notes, and move each of '
                                "the 9 files into the matching folder.")
    total = time.time() - start
finally:
    agent.stop()
    close_app()
right, took = len(set(there()) & set(WANT)), last_change() - start
(RUN / "events.txt").write_text("\n".join(f"{e.kind} {e.tool or ''} {e.text or ''} {e.data}" for e in events), encoding="utf-8")
print(f"files: {took:.1f} s to the last move ({total:.1f} s to the agent's last word), {right} of 9 right, {len(there())} files there, "
      f"model {agent_settings().model}, {about(events)}", flush=True)
if right == 9:
    print(asyncio.run(again([e.data["input"] for e in events if e.kind == "tool_call" and e.tool == "run_command"])))
sys.stdout.flush()
os._exit(0 if right == 9 else 1)
