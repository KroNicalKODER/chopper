"""The continue keys of a paused live screen, without touching the screen: the real guard code and the real tasks, key events
made up in memory, a stand-in for the desktop worker.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_live_continue.py   (cwd = chopper/)
"""
import ctypes
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_live_continue")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8861", CHOPPER_SCREENS_LIVE_QUIET_S="0")

from chopper.core import usertasks  # noqa: E402
from chopper.core.result import ok  # noqa: E402
from chopper.mcp import tools_desktop as tools  # noqa: E402
from chopper.surfaces.desktop.worker import live_guard as guard  # noqa: E402

CTRL, SHIFT, SPACE, ESC, DOWN, UP = 0xA2, 0xA0, 0x20, 0x1B, 0x100, 0x101
CHECKS, DONE = [], []


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


def key(vk, msg, injected=False):
    k = guard._KBD(vk=vk, flags=guard.LLKHF_INJECTED if injected else 0)
    return guard._on_key(0, msg, ctypes.addressof(k))


def combo(injected=False):
    return [key(CTRL, DOWN, injected), key(SHIFT, DOWN, injected), key(SPACE, DOWN, injected)]


def worker(op, params, timeout):
    if op == "ping":
        return ok({"live": guard.status()})
    if op == "live_resume":
        guard.resume()
    elif op == "live_stop":
        guard.stop()
    elif refusal := guard.blocked(op):
        return refusal
    else:
        DONE.append((op, params["n"]))
    return ok({"n": params.get("n")})


session = SimpleNamespace(session_id="s1", run_id="r1", isolated=False, client=SimpleNamespace(call=worker))
tools.sessions.get = lambda _sid: session


def act(n):
    return tools._call("s1", "invoke", {"n": n}, 10)


def tid(out):
    return ((out.get("error") or {}).get("details") or {}).get("task_id")


combo()
for vk in (SPACE, SHIFT, CTRL):
    key(vk, UP)
check("1 the keys pressed while Chopper works leave it working", guard.status()["mode"] == "running")
guard._touched("mouse")
first, rest = act(1), [act(n) for n in range(2, 8)]
check("2 seven tries while paused make one question", tid(first) and {tid(r) for r in rest} == {tid(first)}
      and len(usertasks.all_tasks()) == 1 and not DONE)
combo(injected=True)
for vk in (SPACE, SHIFT, CTRL):
    key(vk, UP, injected=True)
check("3 key presses made by a program do not continue it", guard.status()["mode"] == "paused")
got = combo()
held = guard.status()["mode"]
up = key(SPACE, UP)
key(SHIFT, UP)
still = guard.status()["mode"]
key(CTRL, UP)
check("4 it goes on only when all keys are up, and other apps do not get the Space", held == still == "paused"
      and got[2] == up == 1 and guard.status()["mode"] == "running")
t = usertasks.wait([tid(first)], 5)[0]
check("5 the waiting action was done once and the question is answered", t.state == "approved" and DONE == [("invoke", 1)],
      f"{t.state} {DONE}")
check("6 the next action runs", act(8)["ok"] and DONE[-1] == ("invoke", 8))
guard._touched("mouse")
second = act(9)
check("7 a new pause asks anew", tid(second) not in (None, tid(first)))
key(ESC, DOWN), key(ESC, UP), key(ESC, DOWN), key(ESC, UP)
t = usertasks.wait([tid(second)], 5)[0]
combo(), [key(vk, UP) for vk in (SPACE, SHIFT, CTRL)]
check("8 Esc twice while paused answers no, nothing is done, and the keys do not undo a stop", t.state == "rejected"
      and ("invoke", 9) not in DONE and guard.status()["mode"] == "stopped" and act(10)["error"]["details"].get("stopped"), t.state)
print(f"\n{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
sys.stdout.flush()
os._exit(0 if all(CHECKS) else 1)
