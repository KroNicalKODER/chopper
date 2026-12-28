"""B21 part 2: live screen controls. Needs the user at the computer: it opens the test app on the live screen.

Through the MCP tool layer, scratch DB and logs; the probe approves tasks in process (usertasks.decide) on the user's
behalf, the user only moves the mouse and presses keys when the instruction window (top right) says so.
Checks: the approve card carries the reason; a non-activating, click-through banner is on top while the session is open;
Chopper's own SendInput keys do not pause it; the user's mouse pauses it, read-only calls still work, the next acting call
becomes a "Continue?" task, Approve resumes and does it; the user's key pauses it and Reject stops it for good; one Esc
does nothing, Esc twice stops; after end_session no banner, test app or worker is left.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_live_screen.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_live_screen")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_GUARD_APPROVE_TIMEOUT_S="60")
import psutil  # noqa: E402
import win32api  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402
import win32process  # noqa: E402
from PIL import ImageGrab  # noqa: E402

from chopper.core import usertasks  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.desktop import session as sessions  # noqa: E402

CHECKS: list[tuple[str, bool]] = []
STEP_S = 60
NOTE: queue.Queue = queue.Queue()


def check(name, cond, info=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


def say(text):
    print(f">> {text}", flush=True)
    NOTE.put(text)


def notes():
    import tkinter as tk
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.geometry(f"460x120+{root.winfo_screenwidth() - 480}+60")
    label = tk.Label(root, text="", wraplength=440, justify="left", font=("Segoe UI", 13, "bold"),
                     bg="#14213d", fg="white", padx=12, pady=10)
    label.pack(fill="both", expand=True)

    def tick():
        try:
            while True:
                label.config(text="Chopper probe\n" + NOTE.get_nowait())
        except queue.Empty:
            pass
        root.after(200, tick)
    tick()
    root.mainloop()


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:300], flush=True)
    return out


def task_id(out):
    return ((out.get("error") or {}).get("details") or {}).get("task_id")


async def decided(s, tid, decision):
    usertasks.decide(tid, decision)
    out = await call(s, "wait_for_user_tasks", task_ids=[tid], timeout_s=30)
    return out["data"]["tasks"][0]


def live(sid):
    return sessions.get(sid).client.call("ping", {}, timeout=10)["data"]["live"]


async def until(cond, timeout=STEP_S):
    for _ in range(int(timeout / 0.25)):
        if v := cond():
            return v
        await asyncio.sleep(0.25)
    return None


def banners():
    found = []
    win32gui.EnumWindows(lambda h, _: found.append(h) if win32gui.GetClassName(h) == "ChopperLiveBanner"
                         and win32gui.IsWindowVisible(h) else None, None)
    return found


def strip(name):
    """Top of the main monitor, full width, in its own pixels; colours are checked by eye."""
    img = ImageGrab.grab()
    img.crop((0, 0, img.width, img.height // 12)).save(RUN / name)


def probe_has_focus():
    fg = win32gui.GetForegroundWindow()
    return fg and win32process.GetWindowThreadProcessId(fg)[1] == os.getpid()


async def open_live(s, reason):
    out = await call(s, "start_session", isolated=False, reason=reason)
    tid = task_id(out)
    reason_ok = bool(tid) and reason in out["error"]["message"]
    t = await decided(s, tid, "approve")
    return (t.get("result") or {}).get("data", {}).get("session_id"), reason_ok


async def ref(s, target, keyword, action=None):
    found = await call(s, "find_elements", target=target, keywords=[keyword])
    matches = [m for r in found["data"]["results"] for m in r["matches"] if not action or action in m["actions"]]
    return matches[0]["ref"] if matches else None


async def main():
    threading.Thread(target=notes, daemon=True).start()
    s = build_server()
    before = {p.pid for p in psutil.process_iter()}
    sid = sid2 = None
    try:
        say("Hands off the mouse and keyboard until I ask. Opening the test app on your screen...")
        sid, reason_ok = await open_live(s, "probe: live screen controls")
        check("1 approve card carries the agent's reason; Approve opened the live session", reason_ok and sid)
        await asyncio.sleep(0.5)
        b = banners()
        tops = sorted(m[2][1] for m in win32api.EnumDisplayMonitors())
        rects = [win32gui.GetWindowRect(h) for h in b]

        def fine(h, r):
            ex = win32gui.GetWindowLong(h, win32con.GWL_EXSTYLE)
            mid = ((r[0] + r[2]) // 2, (r[1] + r[3]) // 2)
            return (ex & win32con.WS_EX_TOPMOST and ex & win32con.WS_EX_NOACTIVATE and ex & win32con.WS_EX_TRANSPARENT
                    and win32gui.GetForegroundWindow() != h and win32gui.WindowFromPoint(mid) != h)
        check("2 a banner at the top of every monitor, topmost, never activated, click-through",
              b and sorted(r[1] for r in rects) == tops and all(fine(h, r) for h, r in zip(b, rects)),
              f"monitors={len(tops)} rects={rects}")
        strip("banner_running.png")

        win = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp"]))["data"]["window"]
        hwnd = win["hwnd"]
        t = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
        await asyncio.sleep(2.5)  # past the quiet time
        name = await ref(s, t, "Customer name", "value")
        out = await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": name}, value="Live One")
        keys = await call(s, "type_keys", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, t, "City", "value")},
                          text="Pune", expect={"query": {"control_type": "Edit", "name": "City"}, "value_equals": "Pune"})
        check("3 set_value and Chopper's own keystrokes ran; its input did not pause it",
              out["ok"] and keys["ok"] and live(sid)["mode"] == "running")

        say("NOW: move your mouse a little, then let go of it.")
        paused = await until(lambda: live(sid)["mode"] == "paused")
        say("Thanks, hands off again.")
        await asyncio.sleep(0.6)
        strip("banner_paused.png")
        check("4 your mouse paused it; the banner turned amber", paused and live(sid)["touched"] == "mouse",
              "colour: banner_paused.png")
        read = await call(s, "find_elements", target=t, keywords=["Customer name"])
        out = await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": name}, value="Live Two")
        tid = task_id(out)
        card = usertasks.get(tid) if tid else None
        check("5 read-only calls still work; the next action became a 'Continue?' task",
              read["ok"] and card and "mouse" in card.reason and "Continue" in card.reason, card.reason if card else out)
        done = await decided(s, tid, "approve") if tid else {}
        res = done.get("result") or {}
        check("6 Approve resumed and did the action", done.get("state") == "approved" and res.get("ok")
              and live(sid)["mode"] == "running", json.dumps(res)[:200])

        await asyncio.sleep(2.5)
        say("NOW: press the Shift key once.")
        paused = await until(lambda: live(sid)["mode"] == "paused")
        say("Thanks, hands off again.")
        out = await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": name}, value="Live Three")
        tid = task_id(out)
        done = await decided(s, tid, "reject") if tid else {}
        after = await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": name}, value="Live Four")
        check("7 your key paused it; Reject stopped it for good",
              paused and done.get("state") == "rejected" and live(sid)["mode"] == "stopped"
              and not after["ok"] and (after["error"]["details"] or {}).get("stopped"))
        ended = await call(s, "end_session", session_id=sid)
        sid = None
        await asyncio.sleep(1.0)
        check("8 end_session: banner and test app gone", ended["ok"] and not banners() and not win32gui.IsWindow(hwnd))

        say("NOW: click once on THIS dark box, so your Esc presses come here and not to VS Code.")
        focused = await until(probe_has_focus)
        check("8b the instruction box has focus before the Esc steps", focused)
        say("Thanks, hands off again.")
        sid2, _ = await open_live(s, "probe: Esc twice")
        await asyncio.sleep(2.5)
        say("NOW: press Esc ONCE, then wait.")
        await asyncio.sleep(6)
        once_mode = live(sid2)["mode"]
        say("NOW: press Esc TWICE quickly.")
        stopped = await until(lambda: live(sid2)["mode"] == "stopped")
        say("Done. Thanks! Cleaning up...")
        await asyncio.sleep(0.4)
        strip("banner_stopped.png")
        out = await call(s, "list_windows", session_id=sid2)
        act = await call(s, "launch_app", session_id=sid2, argv=[sys.executable, "-m", "chopper.testapp"])
        check("9 one Esc did nothing; Esc twice stopped it; acting calls refused, read-only still work",
              once_mode == "running" and stopped and out["ok"] and not act["ok"]
              and (act["error"]["details"] or {}).get("stopped"))
        await call(s, "end_session", session_id=sid2)
        sid2 = None
        await asyncio.sleep(1.0)
        left = []
        for p in psutil.process_iter():
            try:
                if p.pid not in before and "chopper" in " ".join(p.cmdline()).lower():
                    left.append(p.name())
            except psutil.Error:
                pass
        check("10 nothing left: no banner, no worker or test app", not banners() and not left, str(left))
    finally:
        for x in (sid, sid2):
            if x:
                sessions.end_session(x)
    print(f"\n{sum(ok for _, ok in CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return all(ok for _, ok in CHECKS)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
