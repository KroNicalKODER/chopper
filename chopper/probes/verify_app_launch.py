"""B21: apps that escape the hidden desktop fail fast, are remembered, and hand-offs stop waiting.

MCP tool layer, scratch DB, logs and app memory under artifacts/. User-approved 2026-12-20: Calculator may briefly
appear on the live screen (Chopper closes it). Checks: calc.exe on a hidden desktop returns live_screen_needed in seconds
(not the 30 s discovery wait) and its window is gone; a second launch is refused from memory without opening anything;
an Explorer folder still opens on the hidden desktop; a launcher that exits 0 with no window stops after the grace.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_app_launch.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import time
from pathlib import Path

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_app_launch")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_SCREENS_APP_MEMORY_FILE=str(RUN / "app_launch.json"),
                  CHOPPER_SCREENS_HANDOFF_GRACE_S="2")
from chopper.mcp.server import build_server  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond, info=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""))


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:260])
    return out


def calculators() -> set[int]:
    return {p.pid for p in psutil.process_iter(["name"]) if p.info["name"] == "CalculatorApp.exe"}


async def timed(s, **args):
    t0 = time.time()
    out = await call(s, "launch_app", **args)
    return out, round(time.time() - t0, 1)


async def main():
    s = build_server()
    sid = (await call(s, "start_session"))["data"]["session_id"]
    try:
        await call(s, "list_sessions")  # warm the redactor so timings measure the launch
        await call(s, "check_command_policy", argv=["calc.exe"])
        before = calculators()
        out, secs = await timed(s, session_id=sid, argv=["calc.exe"])
        d = (out.get("error") or {}).get("details") or {}
        check("1 calc.exe on a hidden desktop: live_screen_needed, escaped as CalculatorApp.exe, in under 10 s",
              not out["ok"] and d.get("live_screen_needed") and any(e["process"] == "CalculatorApp.exe" for e in d["escaped"])
              and secs < 10, f"{secs} s")
        await asyncio.sleep(3)
        check("2 the escaped Calculator was closed", not (calculators() - before))
        memory = json.loads((RUN / "app_launch.json").read_text(encoding="utf-8"))
        before = calculators()
        out, secs = await timed(s, session_id=sid, argv=["calc.exe"])
        await asyncio.sleep(1.5)
        check("3 second launch refused from memory in under 1 s, nothing opened",
              not out["ok"] and out["resolved_by"] == "app_launch_memory" and secs < 1 and not (calculators() - before)
              and "calc.exe" in memory, f"{secs} s")
        folder = RUN / "B21 folder"
        folder.mkdir()
        out, secs = await timed(s, session_id=sid, argv=["explorer.exe", str(folder)])
        await asyncio.sleep(1.5)  # Explorer names the window after its folder a moment after showing it
        titles = [w["title"] for w in (await call(s, "list_windows", session_id=sid))["data"]["windows"]
                  if w["class"] == "CabinetWClass"]
        check("4 an Explorer folder still opens on the hidden desktop", out["ok"] and out["data"]["window"]
              and out["data"]["window"]["class"] == "CabinetWClass" and any("B21 folder" in t for t in titles),
              f"{secs} s, {titles}")
        out, secs = await timed(s, session_id=sid, argv=["cmd.exe", "/c", "exit", "0"], discovery_timeout=30)
        check("5 a launcher exiting 0 with no window stops after the grace, not the 30 s timeout",
              out["ok"] and out["data"]["discovery_timed_out"] and secs < 8, f"{secs} s")
    finally:
        await call(s, "end_session", session_id=sid)
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
