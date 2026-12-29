"""Does a browser window that Chopper puts away really go away, and stay away? Prints the states over time; for the Mac test.
Run: python probes/window_states.py [picture folder]   (needs a screen; CHOPPER_BROWSER_MODE chooses the browser)
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

d = tempfile.mkdtemp()
os.environ.update(CHOPPER_DATA_DIR=d, CHOPPER_LOGS_DIR=d + "/logs", CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_SCREENS_HANDOVER="false")
from chopper.surfaces.browser import surface  # noqa: E402

SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None


def bounds(name):
    def go(w):
        cdp = w.page.context.new_cdp_session(w.page)
        try:
            got = cdp.send("Browser.getWindowForTarget")
            return surface.ok({"s": (got["windowId"], got["bounds"]), "v": w.page.evaluate("document.visibilityState")})
        finally:
            cdp.detach()
    r = surface._run(name, go)
    return f"{r['data']['s']} {r['data']['v']}" if r["ok"] else r["error"]


def put(name, *steps):
    """Bare browser commands, to see which of them the system follows."""
    def go(w):
        cdp = w.page.context.new_cdp_session(w.page)
        try:
            wid = cdp.send("Browser.getWindowForTarget")["windowId"]
            for b in steps:
                cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": b})
                time.sleep(0.5)
            return surface.ok({})
        finally:
            cdp.detach()
    surface._run(name, go)


def watch(step, names=("a", "b")):
    t0 = time.monotonic()
    for wait in (0, 0.5, 1.5):
        time.sleep(wait)
        print(f"{step} +{time.monotonic() - t0:.1f}s", {n: bounds(n) for n in names}, flush=True)
    if SHOTS and sys.platform == "darwin":
        SHOTS.mkdir(exist_ok=True)
        subprocess.run(["screencapture", "-x", str(SHOTS / f"{step.replace(' ', '_')}.png")])


try:
    surface.navigate("https://example.com", window="a")
    watch("1 a opened", ("a",))
    surface.navigate("https://example.org", window="b")
    watch("2 b opened")
    for step, name, state in (("3 a put away again", "a", "minimized"), ("4 b shown", "b", "normal"), ("5 b put away", "b", "minimized")):
        print(step, "read back:", surface.show_window(name, state).get("data"), flush=True)
        watch(step)
    small = {"left": 40, "top": 40, "width": 600, "height": 400}
    put("a", {"windowState": "normal"}, small)
    watch("6 a small")
    put("a", {"windowState": "minimized"})
    watch("7 a small then put away")
finally:
    surface.shutdown()
