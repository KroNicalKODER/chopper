"""Chopper without its Windows part, simulated on Windows: the Windows libraries are refused and core/osys.py says "not Windows".
Not a replacement for a run on a real Linux or Mac. Run: .venv python probes/verify_split.py"""
import asyncio
import os
import sys
import tempfile

import mcp.server.mcpserver  # noqa: F401  on Windows this library itself needs some of them
import playwright.sync_api  # noqa: F401

os.environ.update({k: tempfile.mkdtemp() for k in ("CHOPPER_DATA_DIR", "CHOPPER_LOGS_DIR", "CHOPPER_ARTIFACTS_DIR")})
WINDOWS_ONLY = ("win32", "pywinauto", "comtypes")
for m in [m for m in sys.modules if m.startswith(WINDOWS_ONLY)]:
    del sys.modules[m]


class Refuse:
    def find_spec(self, name, path=None, target=None):
        if name.startswith(WINDOWS_ONLY):
            raise ImportError(f"{name} is not there outside Windows")


sys.meta_path.insert(0, Refuse())
import chopper.core.osys as osys  # noqa: E402

osys.WINDOWS = False
from chopper.mcp import server, tools_chops  # noqa: E402
from chopper.packs import engine  # noqa: E402
from chopper.trajectory import replay  # noqa: E402
from chopper.trajectory.record import StepSpec  # noqa: E402
from chopper.viewer import server as app  # noqa: E402

results = []


def check(name, good, info=""):
    results.append(bool(good))
    print("ok  " if good else "FAIL", name, info)


tools = asyncio.run(server.build_server().list_tools())
tools = {t.name: t for t in getattr(tools, "tools", tools)}
check("browser, terminal and Chop tools are there", {"browser_click", "run_command", "replay", "find_elements"} <= set(tools), len(tools))
check("no desktop tools", not {"start_session", "launch_app", "set_value", "post_stroke"} & set(tools))
check("find_elements offers no desktop target", "desktop" not in str(tools["find_elements"]).lower())
check("instructions do not teach the desktop", "start_session" not in server.INSTRUCTIONS and "hwnd" not in server.INSTRUCTIONS)
check("the app loads and lists no desktops", app.list_desktops() == [])
check("Windows-only packs are left out", sorted(engine.load_all()) == ["job-apply", "shopping"])


class Store:
    def latest_verified(self, slug):
        from types import SimpleNamespace  # noqa: F401
        from dataclasses import make_dataclass
        return make_dataclass("View", ["version_id", "steps"])("v", [STEP])


STEP = StepSpec(**{**{f: None for f in StepSpec.__dataclass_fields__}, "step_key": "s001", "surface": "desktop",
                   "action": "start_session", "inputs": {}})
out = replay.replay("form", Store(), tools_chops.TOOLS)
check("a Chop with desktop steps is refused before anything runs", not out["ok"] and "Windows only" in out["error"]["message"], out["error"]["message"])
print(f"{sum(results)}/{len(results)}")
sys.exit(not all(results))
