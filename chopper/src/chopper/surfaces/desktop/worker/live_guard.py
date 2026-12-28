"""Live screen guard (isolated=false): a banner on top, Esc twice stops Chopper, the user's own input pauses it,
Ctrl+Shift+Space lets it go on.

Real input is told apart from Chopper's by the hooks' injected flag (SendInput sets it). One thread owns the banner
window, both low-level hooks and their message loop.
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

import win32api
import win32con
import win32gui

from ....core.errors import Code
from ....core.result import err
from ....core.settings import screens_settings

CLASS = "ChopperLiveBanner"
TEXT = {
    "running": "Chopper is using your screen  \u00b7  press Esc twice to stop",
    "paused": "Chopper paused  \u00b7  Ctrl+Shift+Space: continue  \u00b7  Esc twice: stop",
    "stopped": "Chopper stopped  \u00b7  it will not act on your screen again",
}
COLOR = {"running": 0x0060A0F0, "paused": 0x0040C0F0, "stopped": 0x00909090}  # BGR: aviation orange, amber, grey
SIZE = (620, 34)
WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
LLKHF_INJECTED, LLMHF_INJECTED = 0x10, 0x01
EX_STYLE = (win32con.WS_EX_TOPMOST | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE
            | win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT)  # never focused, clicks pass through

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class _KBD(ctypes.Structure):
    _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _MSE(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
_user32.SetWindowsHookExW.restype = wintypes.HHOOK
_user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_user32.CallNextHookEx.restype = LRESULT

_state = {"mode": "running", "touched": None, "quiet_until": 0.0, "esc": 0.0, "acting": False, "hwnds": [], "going_on": False}
_CTRL, _SHIFT = {0x11, 0xA2, 0xA3}, {0x10, 0xA0, 0xA1}
_down: set[int] = set()  # the user's own keys held right now
_lock = threading.Lock()
_procs: list = []  # keep the ctypes callbacks alive


def active() -> bool:
    return bool(_state["hwnds"])


def status() -> dict:
    return {"mode": _state["mode"], "touched": _state["touched"]}


def _set_mode(mode: str) -> None:
    _state["mode"] = mode
    for hwnd in _state["hwnds"]:
        win32gui.InvalidateRect(hwnd, None, True)


def _touched(what: str) -> None:
    with _lock:
        if _state["mode"] == "running" and time.monotonic() >= _state["quiet_until"]:
            _state["touched"] = what
            _set_mode("paused")


def _continue_key(vk: int, down: bool) -> bool:
    """Ctrl+Shift+Space while paused; True: other apps must not get this key. Goes on once the keys are up, or Chopper's
    own typing would run together with a held Ctrl."""
    (_down.add if down else _down.discard)(vk)
    if down and vk == win32con.VK_SPACE and _state["mode"] == "paused" and _down & _CTRL and _down & _SHIFT:
        _state["going_on"] = True
    ours = _state["going_on"] and vk == win32con.VK_SPACE
    if _state["going_on"] and not _down & (_CTRL | _SHIFT | {win32con.VK_SPACE}):
        _state["going_on"] = False
        resume()
    return ours


def _on_key(code, wparam, lparam):
    if code == 0 and not _KBD.from_address(lparam).flags & LLKHF_INJECTED and _continue_key(
            _KBD.from_address(lparam).vk, wparam in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN)):
        return 1
    if code == 0 and wparam in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN):
        k = _KBD.from_address(lparam)
        if not k.flags & LLKHF_INJECTED:
            if k.vk == win32con.VK_ESCAPE:
                now = time.monotonic()
                if now - _state["esc"] <= screens_settings().live_esc_window_s and _state["mode"] != "stopped":
                    stop()
                _state["esc"] = now
            else:
                _touched("keyboard")
    return _user32.CallNextHookEx(None, code, wparam, lparam)


def _on_mouse(code, wparam, lparam):
    if code == 0 and not _MSE.from_address(lparam).flags & LLMHF_INJECTED:
        # SetCursorPos inside Chopper's own click may come through as a plain move
        if not (wparam == win32con.WM_MOUSEMOVE and _state["acting"]):
            _touched("mouse")
    return _user32.CallNextHookEx(None, code, wparam, lparam)


def _wndproc(hwnd, msg, wparam, lparam):
    if msg == win32con.WM_PAINT:
        hdc, ps = win32gui.BeginPaint(hwnd)
        rect = win32gui.GetClientRect(hwnd)
        brush = win32gui.CreateSolidBrush(COLOR[_state["mode"]])
        win32gui.FillRect(hdc, rect, brush)
        win32gui.DeleteObject(brush)
        lf = win32gui.LOGFONT()
        lf.lfFaceName, lf.lfHeight, lf.lfWeight = "Segoe UI", -16, 600
        font = win32gui.CreateFontIndirect(lf)
        old = win32gui.SelectObject(hdc, font)
        win32gui.SetBkMode(hdc, win32con.TRANSPARENT)
        win32gui.SetTextColor(hdc, 0x00201A10)
        win32gui.DrawText(hdc, TEXT[_state["mode"]], -1, rect,
                          win32con.DT_CENTER | win32con.DT_VCENTER | win32con.DT_SINGLELINE)
        win32gui.SelectObject(hdc, old)
        win32gui.DeleteObject(font)
        win32gui.EndPaint(hwnd, ps)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def _run(ready: threading.Event) -> None:
    wc = win32gui.WNDCLASS()
    wc.lpszClassName, wc.lpfnWndProc, wc.hInstance = CLASS, _wndproc, win32api.GetModuleHandle(None)
    wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
    win32gui.RegisterClass(wc)
    w, h = SIZE
    hwnds = []
    for _mon, _dc, (left, top, right, _bottom) in win32api.EnumDisplayMonitors():  # one banner per monitor
        hwnd = win32gui.CreateWindowEx(EX_STYLE, CLASS, "Chopper is using your screen", win32con.WS_POPUP,
                                       (left + right - w) // 2, top, w, h, 0, 0, wc.hInstance, None)
        win32gui.SetLayeredWindowAttributes(hwnd, 0, 235, win32con.LWA_ALPHA)
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
        hwnds.append(hwnd)
    _procs.extend([HOOKPROC(_on_key), HOOKPROC(_on_mouse)])
    module = win32api.GetModuleHandle(None)
    _user32.SetWindowsHookExW(WH_KEYBOARD_LL, _procs[0], module, 0)
    _user32.SetWindowsHookExW(WH_MOUSE_LL, _procs[1], module, 0)
    _state["hwnds"] = hwnds  # shortcut: monitors plugged in mid-session get no banner, re-check on start only
    ready.set()
    win32gui.PumpMessages()


def start() -> None:
    _state["quiet_until"] = time.monotonic() + screens_settings().live_quiet_s
    ready = threading.Event()
    threading.Thread(target=_run, args=(ready,), daemon=True, name="chopper-live-guard").start()
    ready.wait(5.0)


def resume() -> None:
    with _lock:
        if _state["mode"] == "paused":
            _state["touched"] = None
            _state["quiet_until"] = time.monotonic() + screens_settings().live_quiet_s
            _set_mode("running")


def stop() -> None:
    _set_mode("stopped")


def acting(on: bool) -> None:
    _state["acting"] = on


def blocked(op: str) -> dict | None:
    """The refusal for an op while stopped or paused, else None."""
    mode = _state["mode"]
    if mode == "stopped":
        return err(Code.SESSION, "the user stopped Chopper on their live screen; it must not act there again. "
                                 "Call end_session and tell the user what was left undone.", {"stopped": True})
    if mode == "paused":
        return err(Code.PAUSED, "paused: the user used their mouse or keyboard while Chopper worked on their screen",
                   {"touched": _state["touched"], "op": op})
    return None


if __name__ == "__main__":  # self-check of the state machine, no window or hooks
    _state["quiet_until"] = time.monotonic() + 60
    _touched("mouse")
    assert blocked("click") is None, "input during the quiet time must not pause"
    _state["quiet_until"] = 0.0
    _touched("mouse")
    assert blocked("click")["error"]["code"] == Code.PAUSED
    resume()
    assert blocked("click") is None and _state["touched"] is None
    stop()
    _touched("keyboard")
    assert blocked("click")["error"]["details"]["stopped"]
    resume()
    assert _state["mode"] == "stopped", "a stop is final"
    print("live_guard self-check PASS")
