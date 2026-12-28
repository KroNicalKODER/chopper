"""B21 diagnosis: why some apps never show a window on a hidden desktop (user-approved 2026-12-20: Calculator and an
Explorer folder may briefly appear on the live screen; this probe closes only windows that appeared during its run).

For each app: launch_app on a hidden desktop (MCP tool layer, short discovery timeout) while a watcher records every new
process (pid, parent, exe, start/exit time) and every new visible top-level window on the Default desktop (this probe's
desktop). Writes report.json under artifacts/.
Run: .\\.venv\\Scripts\\python.exe probes\\b21_launch_diagnosis.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import threading
import time
from pathlib import Path

import psutil
import win32con
import win32gui
import win32process

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_b21_launch_diagnosis")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false")
from chopper.mcp.server import build_server  # noqa: E402

FOLDER = RUN / "B21 probe folder"
FOLDER.mkdir()
APPS = {"calculator": ["calc.exe"], "explorer_folder": ["explorer.exe", str(FOLDER)]}


def windows() -> dict[int, dict]:
    out = {}

    def cb(h, _):
        if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h):
            out[h] = {"hwnd": h, "title": win32gui.GetWindowText(h), "class": win32gui.GetClassName(h),
                      "pid": win32process.GetWindowThreadProcessId(h)[1]}
    win32gui.EnumWindows(cb, None)
    return out


def pinfo(pid: int) -> dict:
    try:
        p = psutil.Process(pid)
        parent = p.parent()
        return {"pid": pid, "name": p.name(), "exe": p.exe(), "started": round(p.create_time(), 2),
                "ppid": p.ppid(), "parent": parent.name() if parent else None,
                "parent_cmdline": " ".join(parent.cmdline())[:160] if parent else None}
    except Exception as exc:
        return {"pid": pid, "error": type(exc).__name__}


class Watcher(threading.Thread):
    def __init__(self, t0: float) -> None:
        super().__init__(daemon=True)
        self.t0, self.stop, self.procs, self.wins = t0, threading.Event(), {}, {}
        self.before_w = set(windows())
        self.before_p = set(psutil.pids())

    def run(self) -> None:
        while not self.stop.is_set():
            now = round(time.time() - self.t0, 2)
            for pid in set(psutil.pids()) - self.before_p:
                if pid not in self.procs:
                    self.procs[pid] = {**pinfo(pid), "seen_at_s": now}
            for pid, info in self.procs.items():
                if "exited_at_s" not in info and not psutil.pid_exists(pid):
                    info["exited_at_s"] = now
            for h, w in windows().items():
                if h not in self.before_w and h not in self.wins:
                    self.wins[h] = {**w, "appeared_at_s": now, "process": pinfo(w["pid"]).get("name")}
            time.sleep(0.1)


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:240])
    return out


async def main():
    s = build_server()
    report = {}
    for name, argv in APPS.items():
        sid = (await call(s, "start_session"))["data"]["session_id"]
        t0 = time.time()
        w = Watcher(t0)
        w.start()
        out = await call(s, "launch_app", session_id=sid, argv=argv, discovery_timeout=8)
        returned = round(time.time() - t0, 2)
        await asyncio.sleep(2)
        w.stop.set()
        w.join()
        hidden = (await call(s, "list_windows", session_id=sid))["data"]["windows"]
        report[name] = {"argv": argv, "launch_returned_s": returned, "launch_ok": out["ok"],
                        "launch_data": {k: v for k, v in (out.get("data") or {}).items() if k != "process_handle"},
                        "hidden_desktop_windows": hidden, "new_processes": list(w.procs.values()),
                        "live_screen_windows": list(w.wins.values())}
        for h, info in w.wins.items():  # only windows of processes that started during this launch (not the shell's popups)
            if info["pid"] not in w.procs:
                continue
            try:
                win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
        await call(s, "end_session", session_id=sid)
        await asyncio.sleep(2)
    (RUN / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    left = [h for r in report.values() for h in (x["hwnd"] for x in r["live_screen_windows"]) if win32gui.IsWindow(h)]
    print(json.dumps(report, indent=1)[:6000])
    print(f"\nwindows still open on the live screen: {left}; report in {RUN}")


if __name__ == "__main__":
    asyncio.run(main())
