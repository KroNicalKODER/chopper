"""Probe A: does modern Paint draw from posted/sent mouse messages on an INACTIVE named desktop?

Parent (default) creates a fresh named desktop (Chopper_ prefix, so the live viewer can show
it), launches this script as --child there, then cleans up the Paint PIDs it started.
Child verifies its desktop, launches mspaint.exe, finds the white canvas in a PrintWindow
capture, and sends one stroke per target window (M1-M5). Verdict = dark pixels appear along
that stroke's path in a re-capture, never an API return value. If a target passes, it also
draws a circle and a star with it. No SendInput, SwitchDesktop, clipboard or elevation.

Rerun:  .\\.venv\\Scripts\\python.exe probes\\paint_probe.py   (cwd = chopper/)
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import sys
import time
from pathlib import Path

import win32api
import win32con
import win32event
import win32gui
import win32process

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.surfaces.desktop.winapi import capture, desktops, process
from input_probe import _PostNum, _SendNum, _discover_window, _enum_all, _lparam_xy, _terminate_pid

PAINT = "mspaint.exe"  # Win11 packaged Paint via its app execution alias
CHILD_TIMEOUT_MS = 150_000
ENV_RUN_DIR, ENV_DESKTOP = "PROBE_RUN_DIR", "PROBE_DESKTOP"
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x0200, 0x0201, 0x0202, 0x0001
STEP_DELAY = 0.008
SETTLE = 1.0
DARK = 140  # luminance below this counts as ink


# ============================ CHILD (runs ON the named desktop) ============================

def _descendants(top: int) -> list[int]:
    out: list[int] = []
    try:
        win32gui.EnumChildWindows(top, lambda h, _: (out.append(h), True)[1], None)
    except Exception:
        pass
    return out


def _gray(hwnd: int):
    return capture.grab(hwnd).convert("L")


def _find_canvas(img) -> tuple[int, int, int, int] | None:
    """Largest block of rows that share a long white run: (x0, y0, x1, y1) in window pixels."""
    w, h = img.size
    px = img.load()
    rows = []
    for y in range(h):
        best = (0, 0)
        run_start = None
        for x in range(w):
            if px[x, y] >= 250:
                if run_start is None:
                    run_start = x
            elif run_start is not None:
                if x - run_start > best[1] - best[0]:
                    best = (run_start, x)
                run_start = None
        if run_start is not None and w - run_start > best[1] - best[0]:
            best = (run_start, w)
        rows.append(best if best[1] - best[0] >= 100 else None)
    blocks, cur = [], []
    for y, r in enumerate(rows):
        if r and (not cur or abs(r[0] - cur[-1][1][0]) <= 2):
            cur.append((y, r))
        else:
            if len(cur) >= 60:
                blocks.append(cur)
            cur = [(y, r)] if r else []
    if len(cur) >= 60:
        blocks.append(cur)
    if not blocks:
        return None
    b = max(blocks, key=len)
    return (max(r[0] for _y, r in b), b[0][0], min(r[1] for _y, r in b), b[-1][0])


def _stroke(hwnd: int, origin: tuple[int, int], pts: list[tuple[int, int]], send: bool) -> None:
    """pts are window-capture pixels; convert to hwnd client coords via screen coords."""
    fn = _SendNum if send else _PostNum
    client = [win32gui.ScreenToClient(hwnd, (origin[0] + x, origin[1] + y)) for x, y in pts]
    fn(hwnd, WM_MOUSEMOVE, 0, _lparam_xy(*client[0]))
    fn(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, _lparam_xy(*client[0]))
    for cx, cy in client[1:]:
        fn(hwnd, WM_MOUSEMOVE, MK_LBUTTON, _lparam_xy(cx, cy))
        time.sleep(STEP_DELAY)
    fn(hwnd, WM_LBUTTONUP, 0, _lparam_xy(*client[-1]))


def _ink_ratio(before, after, pts: list[tuple[int, int]]) -> float:
    """Share of path points that turned dark (within +-2 px) and were not dark before."""
    b, a = before.load(), after.load()
    hits = 0
    for x, y in pts:
        near = [(x + dx, y + dy) for dx in range(-2, 3) for dy in range(-2, 3)]
        if any(a[p] < DARK and b[p] >= DARK for p in near if 0 <= p[0] < after.width and 0 <= p[1] < after.height):
            hits += 1
    return hits / max(1, len(pts))


def _line(x0, y0, x1, y1, n=40):
    return [(round(x0 + (x1 - x0) * i / n), round(y0 + (y1 - y0) * i / n)) for i in range(n + 1)]


def _circle(cx, cy, r, n=60):
    return [(round(cx + r * math.cos(2 * math.pi * i / n)), round(cy + r * math.sin(2 * math.pi * i / n)))
            for i in range(n + 1)]


def _star(cx, cy, r):
    corners = [(cx + r * math.sin(4 * math.pi * k / 5), cy - r * math.cos(4 * math.pi * k / 5)) for k in range(6)]
    pts = []
    for (ax, ay), (bx, by) in zip(corners, corners[1:]):
        pts += _line(round(ax), round(ay), round(bx), round(by), 15)
    return pts


def _deepest_child_at(top: int, sx: int, sy: int) -> int:
    hwnd = top
    while True:
        child = win32gui.ChildWindowFromPointEx(hwnd, win32gui.ScreenToClient(hwnd, (sx, sy)), 1 | 2 | 4)
        if not child or child == hwnd:
            return hwnd
        hwnd = child


def run_child() -> int:
    run_dir = Path(os.environ[ENV_RUN_DIR])
    expected = os.environ.get(ENV_DESKTOP, "")
    out: dict = {"launched_pids": [], "methods": {}}
    result_path = run_dir / "child.json"
    try:
        actual = desktops.current_desktop_name()
        out["desktop"] = actual
        if actual != expected or actual == desktops.DEFAULT_DESKTOP:
            out["fatal"] = f"refusing to run: on {actual!r}, expected {expected!r}"
            return 1
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

        before = _enum_all()
        handle, pid = process.launch([PAINT], actual)
        win32api.CloseHandle(handle)
        out["launched_pids"].append(pid)
        win = _discover_window(before, "Paint", timeout=30)
        out["paint_window"] = win
        if not win:
            out["fatal"] = "Paint window never appeared"
            return 1
        top = win["hwnd"]
        time.sleep(4)  # XAML island needs a moment to render

        img = _gray(top)
        canvas = _find_canvas(img)
        out["canvas_px"] = canvas
        img.save(run_dir / "paint_before.png")
        if not canvas:
            out["fatal"] = "could not locate the white canvas in the capture"
            return 1
        left, top_y, _r, _b = win32gui.GetWindowRect(top)
        origin = (left, top_y)
        x0, y0, x1, y1 = canvas
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        scx, scy = origin[0] + cx, origin[1] + cy

        kids = {h: win32gui.GetClassName(h) for h in _descendants(top)}
        out["children"] = [{"hwnd": h, "class": c, "rect": win32gui.GetWindowRect(h)} for h, c in kids.items()]

        def contains(h):
            l, t, r, b = win32gui.GetWindowRect(h)
            return l <= scx < r and t <= scy < b

        # Every window covering the canvas centre, posted and sent, plus the top-level window.
        covering = [h for h in kids if contains(h)]
        out["covering"] = [{"hwnd": h, "class": kids[h]} for h in covering]
        deepest = _deepest_child_at(top, scx, scy)
        targets = []
        for h in dict.fromkeys(covering + [deepest] + list(kids)):
            targets += [(f"post_{kids.get(h, 'top')}_{h}", h, False), (f"send_{kids.get(h, 'top')}_{h}", h, True)]
        targets.append((f"post_toplevel_{top}", top, False))

        band = (y1 - y0) / (len(targets) + 1)
        winner = None
        for i, (name, hwnd, send) in enumerate(targets, 1):
            if os.environ.get("PROBE_CENTER"):  # one short stroke through the exact canvas centre
                pts = _line(cx - 40, cy, cx + 40, cy)
            else:
                y = round(y0 + band * i)
                pts = _line(x0 + 12, y, x1 - 12, y)
            rec = {"hwnd": hwnd, "class": win32gui.GetClassName(hwnd) if hwnd else None, "send": send}
            if not hwnd:
                out["methods"][name] = {**rec, "verdict": "FAIL", "reason": "target window not found"}
                continue
            try:
                pre = _gray(top)
                _stroke(hwnd, origin, pts, send)
                time.sleep(SETTLE)
                post = _gray(top)
                ratio = _ink_ratio(pre, post, pts)
                passed = ratio >= 0.5
                rec.update(verdict="PASS" if passed else "FAIL", ink_ratio=round(ratio, 3))
                if passed and winner is None:
                    winner = (hwnd, send)
            except Exception as exc:
                rec.update(verdict="FAIL", error=f"{type(exc).__name__}: {exc}")
            out["methods"][name] = rec
        capture.grab(top).save(run_dir / "paint_after_strokes.png")

        if winner:
            r = min(x1 - x0, y1 - y0) // 4
            shapes = {"circle": _circle(x0 + (x1 - x0) // 4, cy, r), "star": _star(x0 + 3 * (x1 - x0) // 4, cy, r)}
            out["shapes"] = {}
            for name, pts in shapes.items():
                pre = _gray(top)
                _stroke(winner[0], origin, pts, winner[1])
                time.sleep(SETTLE)
                ratio = _ink_ratio(pre, _gray(top), pts)
                out["shapes"][name] = {"verdict": "PASS" if ratio >= 0.5 else "FAIL", "ink_ratio": round(ratio, 3)}
            capture.grab(top).save(run_dir / "paint_shapes.png")
        return 0
    except Exception as exc:
        out["fatal"] = f"{type(exc).__name__}: {exc}"
        return 1
    finally:
        w = out.get("paint_window")
        if w:
            out["window_pid"] = w["pid"]
        result_path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")


# ============================ PARENT (Default desktop) ============================

def _paint_pids() -> set[int]:
    import psutil
    return {p.pid for p in psutil.process_iter(["name"]) if (p.info.get("name") or "").lower() == "mspaint.exe"}


def run_parent() -> int:
    from chopper.core.paths import ARTIFACTS_DIR

    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_dir = ARTIFACTS_DIR / f"{stamp}_paint_probe"
    run_dir.mkdir(parents=True, exist_ok=True)
    before = _paint_pids()
    desktop_name = f"Chopper_paintprobe_{stamp}"
    handle = desktops.create_desktop(desktop_name)
    env = {**os.environ, ENV_RUN_DIR: str(run_dir), ENV_DESKTOP: desktop_name, "PYTHONUTF8": "1",
           "PYTHONPATH": os.pathsep.join([str(Path(__file__).parent), os.environ.get("PYTHONPATH", "")])}
    report: dict = {"run_dir": str(run_dir), "desktop": desktop_name}
    child_handle = None
    try:
        child_handle, child_pid = process.launch([sys.executable, str(Path(__file__).resolve()), "--child"],
                                                 desktop_name, env=env)
        waited = win32event.WaitForSingleObject(child_handle, CHILD_TIMEOUT_MS)
        report["child_exit"] = "signaled" if waited == win32event.WAIT_OBJECT_0 else f"wait={waited}"
        if waited != win32event.WAIT_OBJECT_0:
            _terminate_pid(child_pid)
    finally:
        child = run_dir / "child.json"
        res = json.loads(child.read_text(encoding="utf-8")) if child.exists() else {"error": "no child JSON"}
        report["result"] = res
        pids = set(res.get("launched_pids", [])) | ({res["window_pid"]} if res.get("window_pid") else set())
        time.sleep(1.0)
        report["cleanup_terminated"] = [{"pid": p, "terminated": _terminate_pid(p)} for p in pids]
        if child_handle:
            win32api.CloseHandle(child_handle)
        report["desktop_closed"] = desktops.close_desktop(handle)
    time.sleep(1.0)
    strays = sorted(_paint_pids() - before)
    report["cleanup_verification"] = {"strays_after": strays, "clean": not strays}
    (run_dir / "results.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    summary = {k: v.get("verdict") for k, v in res.get("methods", {}).items()}
    print(json.dumps({"run_dir": str(run_dir), "canvas_px": res.get("canvas_px"), "methods": summary,
                      "shapes": res.get("shapes"), "fatal": res.get("fatal"), "clean": not strays}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(run_child() if "--child" in sys.argv else run_parent())
