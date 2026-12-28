"""Linux probe: real XTEST mouse/keyboard input on a private Xvfb display, inside WSL.

Runs INSIDE the WSL distro. Starts its own Xvfb (never WSLg's :0 / Wayland), a private
dbus + AT-SPI bus, then per iteration:
  K1  xdotool types into a zenity entry       -> verdict: zenity prints exactly the typed text
  A1  AT-SPI tree lists the zenity "Yes" button with extents
  M1  xdotool moves + clicks that button      -> verdict: zenity exits 0 (Yes)
  M2  xdotool drags a stroke on a Tk canvas   -> verdict: dark pixels along the path in a screenshot
Cleanup kills only PIDs this run started and verifies none survive.

Rerun (from Windows, cwd = chopper/):
  wsl -d Chopper-Ubuntu -- dbus-run-session -- python3 probes/linux_input_probe.py
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

DISPLAY = os.environ.get("PROBE_DISPLAY", ":99")
SCREEN = os.environ.get("PROBE_SCREEN", "1280x800x24")
ITERS = int(os.environ.get("PROBE_ITERS", "3"))
WAIT = float(os.environ.get("PROBE_WAIT_S", "15"))
ARTIFACTS = Path(os.environ.get("CHOPPER_ARTIFACTS_DIR", Path(__file__).resolve().parents[2] / "artifacts"))
DARK = 140
TEXT = "Chopper on Linux 123"

# Private display only; dropping WAYLAND_DISPLAY keeps GTK off WSLg (the user's screen).
ENV = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "PULSE_SERVER")}
ENV.update(DISPLAY=DISPLAY, GDK_BACKEND="x11", NO_AT_BRIDGE="0", GTK_A11Y="atspi")

TK_CANVAS = r"""
import tkinter as tk
r = tk.Tk(); r.title("chopper-canvas"); r.geometry("600x400+100+100")
c = tk.Canvas(r, bg="white", highlightthickness=0); c.pack(fill="both", expand=True)
last = {}
def down(e): last["p"] = (e.x, e.y)
def move(e):
    c.create_line(*last["p"], e.x, e.y, width=4, fill="black"); last["p"] = (e.x, e.y)
c.bind("<ButtonPress-1>", down); c.bind("<B1-Motion>", move)
r.mainloop()
"""

started: list[subprocess.Popen] = []


def spawn(argv: list[str], **kw) -> subprocess.Popen:
    p = subprocess.Popen(argv, env=ENV, start_new_session=True, **kw)
    started.append(p)
    return p


def xdo(*args: str) -> str:
    return subprocess.run(["xdotool", *args], env=ENV, capture_output=True, text=True, timeout=WAIT).stdout.strip()


def find_window(name: str) -> int | None:
    deadline = time.time() + WAIT
    while time.time() < deadline:
        ids = xdo("search", "--onlyvisible", "--name", name).split()
        if ids:
            return int(ids[-1])
        time.sleep(0.2)
    return None


def geometry(wid: int) -> dict:
    out = dict(line.split("=") for line in xdo("getwindowgeometry", "--shell", str(wid)).splitlines())
    return {k: int(v) for k, v in out.items()}


def shot(path: Path) -> Image.Image:
    subprocess.run(["import", "-display", DISPLAY, "-window", "root", str(path)], env=ENV, check=True, timeout=WAIT)
    return Image.open(path).convert("L")


def test_keyboard(run: Path) -> dict:
    p = spawn(["zenity", "--entry", "--title", "chopper-entry", "--text", "type here"],
              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    wid = find_window("chopper-entry")
    if not wid:
        return {"verdict": "FAIL", "reason": "window not found"}
    time.sleep(0.8)
    xdo("windowfocus", "--sync", str(wid))
    xdo("type", "--delay", "40", TEXT)  # no --window: goes through XTEST, not XSendEvent
    shot(run / "k1_typed.png")
    xdo("key", "Return")
    try:
        got = p.communicate(timeout=WAIT)[0].strip()
    except subprocess.TimeoutExpired:
        return {"verdict": "FAIL", "reason": "zenity did not exit"}
    return {"verdict": "PASS" if got == TEXT else "FAIL", "typed": TEXT, "readback": got, "exit": p.returncode}


def _atspi_find(app_name: str, role: str, label: str):
    import pyatspi
    deadline = time.time() + WAIT
    while time.time() < deadline:
        for app in pyatspi.Registry.getDesktop(0):
            if app and app.name == app_name:
                hit = pyatspi.findDescendant(app, lambda a: a.getRoleName() == role and a.name == label)
                if hit:
                    return hit
        time.sleep(0.3)
    return None


def test_atspi_click(run: Path) -> tuple[dict, dict]:
    import pyatspi
    p = spawn(["zenity", "--question", "--title", "chopper-question", "--text", "click Yes"],
              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wid = find_window("chopper-question")
    if not wid:
        return {"verdict": "FAIL", "reason": "window not found"}, {"verdict": "SKIP"}
    btn = _atspi_find("zenity", "push button", "Yes")
    if not btn:
        return {"verdict": "FAIL", "reason": "Yes button not in AT-SPI tree"}, {"verdict": "SKIP"}
    # GTK4 on X11 returns zeros for DESKTOP_COORDS; WINDOW_COORDS + the X window origin is correct.
    b = btn.queryComponent().getExtents(pyatspi.WINDOW_COORDS)
    g = geometry(wid)
    x, y = g["X"] + b.x + b.width // 2, g["Y"] + b.y + b.height // 2
    a1 = {"verdict": "PASS", "button_window_coords": [b.x, b.y, b.width, b.height], "window": g}
    time.sleep(0.5)
    xdo("mousemove", "--sync", str(x), str(y))
    shot(run / "m1_hover.png")
    xdo("click", "1")
    try:
        rc = p.wait(timeout=WAIT)
    except subprocess.TimeoutExpired:
        return a1, {"verdict": "FAIL", "reason": "dialog still open after click", "point": [x, y]}
    return a1, {"verdict": "PASS" if rc == 0 else "FAIL", "exit": rc, "point": [x, y]}


def test_drag(run: Path) -> dict:
    p = spawn([sys.executable, "-c", TK_CANVAS], stderr=subprocess.DEVNULL)
    wid = find_window("chopper-canvas")
    if not wid:
        return {"verdict": "FAIL", "reason": "window not found"}
    time.sleep(0.8)
    g = geometry(wid)
    pts = [(g["X"] + 50 + i * 10, g["Y"] + 200 + (i % 10) * 8) for i in range(50)]
    before = shot(run / "m2_before.png")
    xdo("mousemove", "--sync", *map(str, pts[0]))
    xdo("mousedown", "1")
    for px, py in pts[1:]:
        xdo("mousemove", "--sync", str(px), str(py))
    xdo("mouseup", "1")
    time.sleep(0.5)
    after = shot(run / "m2_after.png")
    b, a = before.load(), after.load()
    hits = sum(any(a[x + dx, y + dy] < DARK <= b[x + dx, y + dy] for dx in (-2, 0, 2) for dy in (-2, 0, 2))
               for x, y in pts[1:])
    ratio = hits / (len(pts) - 1)
    p.terminate()
    return {"verdict": "PASS" if ratio >= 0.8 else "FAIL", "ink_ratio": round(ratio, 3)}


def main() -> int:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_dir = ARTIFACTS / f"{stamp}_linux_input_probe"
    run_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"display": DISPLAY, "screen": SCREEN, "iterations": []}
    try:
        spawn(["Xvfb", DISPLAY, "-screen", "0", SCREEN, "-nolisten", "tcp"], stderr=subprocess.DEVNULL)
        for _ in range(50):
            if subprocess.run(["xdpyinfo"], env=ENV, capture_output=True).returncode == 0:
                break
            time.sleep(0.1)
        else:
            report["fatal"] = "Xvfb did not come up"
            return 1
        spawn(["/usr/libexec/at-spi-bus-launcher", "--launch-immediately"], stderr=subprocess.DEVNULL)
        time.sleep(1.0)
        for i in range(1, ITERS + 1):
            it_dir = run_dir / f"iter{i}"
            it_dir.mkdir()
            res = {"K1_keyboard": test_keyboard(it_dir)}
            res["A1_atspi_tree"], res["M1_click"] = test_atspi_click(it_dir)
            res["M2_drag"] = test_drag(it_dir)
            report["iterations"].append(res)
        return 0
    except Exception as exc:
        report["fatal"] = f"{type(exc).__name__}: {exc}"
        return 1
    finally:
        for p in reversed(started):
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGTERM)
        time.sleep(1.0)
        alive = [p.pid for p in started if p.poll() is None]
        report["cleanup"] = {"started": [p.pid for p in started], "still_alive": alive, "clean": not alive}
        (run_dir / "results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        summary = [{k: v.get("verdict") for k, v in it.items()} for it in report["iterations"]]
        print(json.dumps({"run_dir": str(run_dir), "summary": summary, "fatal": report.get("fatal"),
                          "clean": report["cleanup"]["clean"]}, indent=2))


if __name__ == "__main__":
    sys.exit(main())
