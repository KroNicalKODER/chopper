"""Chopper's breakable test app (B8): a native Win32 form plus a drawing canvas.

Labels, positions and the chaos switch come from a JSON config, so a demo can break a recorded
Chop on purpose ("chaos": true applies "chaos_changes" per control id). Native controls, not Tk:
Tk 8.6 widgets are invisible to UIA. The canvas draws posted mouse messages (post_stroke).
Run: python -m chopper.testapp [--config path]
"""
from __future__ import annotations

import argparse
import ctypes
import json
from pathlib import Path

import win32api
import win32con
import win32gui

DEFAULT_CONFIG = Path(__file__).with_name("form.json")
CANVAS_CLASS = "ChopperCanvas"
_CLASS = {"label": "STATIC", "edit": "EDIT", "button": "BUTTON", "check": "BUTTON"}
_STYLE = {"label": 0, "edit": win32con.WS_BORDER | win32con.ES_AUTOHSCROLL | win32con.WS_TABSTOP,
          "button": win32con.BS_PUSHBUTTON | win32con.WS_TABSTOP,
          "check": win32con.BS_AUTOCHECKBOX | win32con.WS_TABSTOP}


def load(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if cfg.get("chaos"):
        changes = cfg.get("chaos_changes", {})
        for c in cfg["controls"]:
            c.update(changes.get(c["id"], {}))
    return cfg


class App:
    def __init__(self, cfg: dict) -> None:
        self.cfg, self.hwnds, self.ids = cfg, {}, {}
        self.strokes, self.last, self.mem = 0, None, None
        inst = win32api.GetModuleHandle(None)
        for name, proc, bg in (("ChopperTestApp", self._main_proc, win32con.COLOR_BTNFACE + 1),
                               (CANVAS_CLASS, self._canvas_proc, 0)):
            wc = win32gui.WNDCLASS()
            wc.lpszClassName, wc.lpfnWndProc, wc.hInstance = name, proc, inst
            wc.hCursor, wc.hbrBackground = win32gui.LoadCursor(0, win32con.IDC_ARROW), bg
            win32gui.RegisterClass(wc)
        k = self.scale = ctypes.windll.user32.GetDpiForSystem() / 96  # config is in 96-DPI units
        w, h = cfg.get("size", [520, 460])
        self.main = win32gui.CreateWindow("ChopperTestApp", cfg["title"], win32con.WS_OVERLAPPEDWINDOW,
                                          100, 100, round(w * k), round(h * k), 0, 0, inst, None)
        lf = win32gui.LOGFONT()
        lf.lfHeight, lf.lfFaceName = -round(15 * k), "Segoe UI"
        font = self.font = win32gui.CreateFontIndirect(lf)  # pywin32 deletes GDI objects on GC: keep a reference
        for n, c in enumerate(cfg["controls"]):
            cls = CANVAS_CLASS if c["type"] == "canvas" else _CLASS[c["type"]]
            style = win32con.WS_CHILD | win32con.WS_VISIBLE | _STYLE.get(c["type"], win32con.WS_BORDER)
            x, y, cw, ch = (round(c[key] * k) for key in ("x", "y", "w", "h"))
            hwnd = win32gui.CreateWindow(cls, c.get("text", ""), style, x, y, cw, ch, self.main, 100 + n, inst, None)
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, font, 0)
            self.hwnds[c["id"]], self.ids[100 + n] = hwnd, c["id"]
        win32gui.ShowWindow(self.main, win32con.SW_SHOW)

    def _set(self, cid: str, text: str) -> None:
        if cid in self.hwnds:
            win32gui.SetWindowText(self.hwnds[cid], text)

    def _main_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_COMMAND and self.ids.get(win32api.LOWORD(wparam)) == "submit":
            express = win32gui.SendMessage(self.hwnds["express"], win32con.BM_GETCHECK, 0, 0) if \
                "express" in self.hwnds else 0
            filled = all(win32gui.GetWindowText(self.hwnds[c["id"]]).strip()
                         for c in self.cfg["controls"] if c["type"] == "edit")
            self._set("status", "Status: order submitted" + (" (express)" if express else "") if filled
                      else "Status: fill every field")
            return 0
        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _canvas_dc(self, hwnd):
        if self.mem is None:
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            screen = win32gui.GetDC(hwnd)
            self.mem = win32gui.CreateCompatibleDC(screen)
            self.gdi = [win32gui.CreateCompatibleBitmap(screen, right, bottom),
                        win32gui.CreatePen(win32con.PS_SOLID, max(3, round(3 * self.scale)), 0)]  # kept alive
            win32gui.SelectObject(self.mem, self.gdi[0])
            win32gui.ReleaseDC(hwnd, screen)
            win32gui.FillRect(self.mem, (0, 0, right, bottom), win32gui.GetStockObject(win32con.WHITE_BRUSH))
            win32gui.SelectObject(self.mem, self.gdi[1])
        return self.mem

    def _canvas_proc(self, hwnd, msg, wparam, lparam):
        xy = (lparam & 0xFFFF, (lparam >> 16) & 0xFFFF)  # client coords; only read for mouse messages
        if msg == win32con.WM_LBUTTONDOWN:
            self.last = xy
            return 0
        if msg == win32con.WM_MOUSEMOVE and wparam & win32con.MK_LBUTTON and self.last:
            dc = self._canvas_dc(hwnd)
            win32gui.MoveToEx(dc, *self.last)
            win32gui.LineTo(dc, *xy)
            self.last = xy
            win32gui.InvalidateRect(hwnd, None, False)
            return 0
        if msg == win32con.WM_LBUTTONUP and self.last:
            self.last, self.strokes = None, self.strokes + 1
            self._set("strokes", f"Strokes: {self.strokes}")
            return 0
        if msg in (win32con.WM_PAINT, win32con.WM_PRINTCLIENT):
            dc, ps = (wparam, None) if msg == win32con.WM_PRINTCLIENT else win32gui.BeginPaint(hwnd)
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            win32gui.BitBlt(dc, 0, 0, right, bottom, self._canvas_dc(hwnd), 0, 0, win32con.SRCCOPY)
            if ps is not None:
                win32gui.EndPaint(hwnd, ps)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def main() -> None:
    # Draw at the real DPI: without this Windows bitmap-scales the window (blurry, and PrintWindow returns it
    # small inside a larger black frame). Per-monitor v2; the hidden desktop uses the system DPI.
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    parser = argparse.ArgumentParser(prog="python -m chopper.testapp")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--canvas", action="store_true", help="canvas-only layout for drawing (canvas.json)")
    args = parser.parse_args()
    App(load(DEFAULT_CONFIG.with_name("canvas.json") if args.canvas else args.config))
    win32gui.PumpMessages()


if __name__ == "__main__":
    main()
