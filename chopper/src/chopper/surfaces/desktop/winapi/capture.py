"""Window capture via Win32 PrintWindow.

pywinauto's capture_as_image() fails on a named desktop with "BitBlt failed";
PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT) is the proven route. Proven for
Notepad only. A successful API call is not proof of useful pixels, so the
result always reports whether the frame looked blank.
"""
from __future__ import annotations

import ctypes
from pathlib import Path

import win32gui
import win32ui
from PIL import Image

from ....core.errors import ChopperError, Code

PW_RENDERFULLCONTENT = 2

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
_user32.PrintWindow.restype = ctypes.c_bool


def capture_window(hwnd: int, out_path: Path) -> dict:
    image = grab(hwnd)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(out_path)
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise ChopperError(Code.CAPTURE, "screenshot file missing or empty")
    extrema = image.convert("L").getextrema()
    return {
        "path": str(out_path),
        "width": image.width,
        "height": image.height,
        "blank": extrema[0] == extrema[1],
        "luminance_range": list(extrema),
    }


def grab(hwnd: int) -> Image.Image:
    """PrintWindow one window into an in-memory RGB image."""
    window_dc = source_dc = memory_dc = bitmap = None
    try:
        if not win32gui.IsWindow(hwnd):
            raise ChopperError(Code.WINDOW, f"invalid window handle: {hwnd}")

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            raise ChopperError(
                Code.CAPTURE, f"invalid window dimensions: {width}x{height}"
            )

        window_dc = win32gui.GetWindowDC(hwnd)
        if not window_dc:
            raise ctypes.WinError(ctypes.get_last_error())

        source_dc = win32ui.CreateDCFromHandle(window_dc)
        memory_dc = source_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(source_dc, width, height)
        memory_dc.SelectObject(bitmap)

        if not _user32.PrintWindow(
            ctypes.c_void_p(hwnd),
            ctypes.c_void_p(memory_dc.GetSafeHdc()),
            PW_RENDERFULLCONTENT,
        ):
            raise ChopperError(Code.CAPTURE, "PrintWindow returned failure", hwnd=hwnd)

        info = bitmap.GetInfo()
        return Image.frombuffer(
            "RGB",
            (info["bmWidth"], info["bmHeight"]),
            bitmap.GetBitmapBits(True),
            "raw",
            "BGRX",
            0,
            1,
        ).copy()
    finally:
        if bitmap is not None:
            _quiet(lambda: win32gui.DeleteObject(bitmap.GetHandle()))
        if memory_dc is not None:
            _quiet(memory_dc.DeleteDC)
        if source_dc is not None:
            _quiet(source_dc.DeleteDC)
        if window_dc:
            _quiet(lambda: win32gui.ReleaseDC(hwnd, window_dc))


def _quiet(fn) -> None:
    try:
        fn()
    except Exception:
        pass
