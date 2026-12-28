"""Frame source for the live viewer. Runs ON a Chopper named desktop (launched by
viewer/server.py with CreateProcess + lpDesktop) and streams composited JPEG frames
of that desktop's top-level windows as JSONL on stdout. Read-only: it never sends
input or messages to any window.
"""
from __future__ import annotations

import base64
import ctypes
import io
import os
import sys
import time
import zlib

import win32api
import win32con
import win32gui
from PIL import Image, ImageDraw

from ..surfaces.desktop import ipc
from ..surfaces.desktop.protocol import ENV_EXPECTED_DESKTOP
from ..surfaces.desktop.winapi import capture, desktops
from . import settings

# Desktop/IME/UAC helper windows that are never app content.
SYSTEM_CLASSES = {"UAC_InputIndicatorOverlayWnd", "UAC Input Indicator", "Touch Tooltip Window", "IME",
                  "MSCTFIME UI", "CiceroUIWndFrame", "GDI+ Hook Window Class", "CicLoaderWndClass"}
BACKGROUND = (24, 26, 32)


def _windows() -> list[tuple[int, str, tuple[int, int, int, int]]]:
    """Visible titled top-level windows, top of z-order first."""
    found = []

    def cb(hwnd, _):
        try:
            if (win32gui.IsWindowVisible(hwnd) and not win32gui.IsIconic(hwnd)
                    and win32gui.GetWindowText(hwnd) and win32gui.GetClassName(hwnd) not in SYSTEM_CLASSES):
                found.append((hwnd, win32gui.GetWindowText(hwnd), win32gui.GetWindowRect(hwnd)))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except win32gui.error:
        if found:  # empty desktop fails with a stale last-error
            raise
    return found


def crop_box(rects: list[tuple[int, int, int, int]], screen: tuple[int, int], margin: int) -> tuple[int, int, int, int]:
    """Union of the window rects plus a margin, kept on the screen."""
    left, top = min(r[0] for r in rects) - margin, min(r[1] for r in rects) - margin
    right, bottom = max(r[2] for r in rects) + margin, max(r[3] for r in rects) + margin
    return max(0, left), max(0, top), min(screen[0], right), min(screen[1], bottom)


def _frame(screen: tuple[int, int]) -> tuple[Image.Image, list[str]]:
    canvas = Image.new("RGB", screen, BACKGROUND)
    windows = _windows()
    for hwnd, _title, (left, top, _r, _b) in reversed(windows):  # paint bottom-up
        try:
            canvas.paste(capture.grab(hwnd), (left, top))
        except Exception:
            continue  # window closed or not capturable this tick
    if not windows:
        ImageDraw.Draw(canvas).text((24, 24), "No windows on this desktop yet", fill=(150, 155, 165))
    elif settings.CROP_MARGIN >= 0:  # the tile shows the apps, not the empty desktop around them
        canvas = canvas.crop(crop_box([r for _h, _t, r in windows], screen, settings.CROP_MARGIN))
    return canvas, [title for _h, title, _r in windows]


def _jpeg(canvas: Image.Image) -> bytes:
    if settings.MAX_WIDTH and canvas.width > settings.MAX_WIDTH:
        canvas = canvas.resize((settings.MAX_WIDTH, round(canvas.height * settings.MAX_WIDTH / canvas.width)))
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=settings.JPEG_QUALITY)
    return buf.getvalue()


def main() -> int:
    out = os.fdopen(os.dup(1), "wb", 0)
    os.dup2(2, 1)
    expected = os.environ.get(ENV_EXPECTED_DESKTOP, "")
    actual = desktops.current_desktop_name()
    if not expected or actual != expected or actual == desktops.DEFAULT_DESKTOP:
        ipc.write_message(out, {"type": "error", "detail": f"capture is on {actual!r}, expected {expected!r}"})
        return 1
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2: real pixel rects
    screen = (win32api.GetSystemMetrics(win32con.SM_CXSCREEN), win32api.GetSystemMetrics(win32con.SM_CYSCREEN))
    seen, moved = None, 0.0
    empty_since = None
    while True:
        started = time.monotonic()
        canvas, titles = _frame(screen)
        now = (canvas.size, zlib.crc32(canvas.tobytes()))
        msg = {"type": "frame", "ts": time.time(), "windows": titles}  # without a picture: still the same one
        if now != seen:
            seen, moved = now, started
            msg["jpeg"] = base64.b64encode(_jpeg(canvas)).decode("ascii")
        # A thread on the desktop keeps it alive; leave once the session has closed everything.
        empty_since = None if titles else (empty_since or started)
        if empty_since and started - empty_since > settings.EMPTY_EXIT_S:
            return 0
        try:
            ipc.write_message(out, msg)
        except OSError:
            return 0  # viewer went away
        fps = settings.STILL_FPS if started - moved > settings.STILL_AFTER_S else settings.FPS
        time.sleep(max(0.0, 1.0 / max(fps, 0.1) - (time.monotonic() - started)))


if __name__ == "__main__":
    if sys.argv[1:] == ["--selfcheck"]:
        assert crop_box([(100, 50, 900, 700)], (1920, 1080), 24) == (76, 26, 924, 724)
        assert crop_box([(-8, -8, 600, 400), (500, 300, 2000, 1200)], (1920, 1080), 24) == (0, 0, 1920, 1080)
        print("ok")
        sys.exit(0)
    sys.exit(main())
