"""Win32 message and MSAA primitives for windowed child controls.

Message-based, not physical input. Explicit argtypes so pointers do not
truncate on x64; SendMessageTimeoutW so a hung target cannot wedge the worker.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
from typing import Iterable

import win32con
import win32gui

from ....core.errors import ChopperError, Code

MESSAGE_TIMEOUT_MS = 5000
SMTO_ABORTIFHUNG = 0x0002
OBJID_CLIENT = 0xFFFFFFFC
CHILDID_SELF = 0

_user32 = ctypes.WinDLL("user32", use_last_error=True)


def _send_fn(lparam_type):
    return ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        wt.HWND,
        ctypes.c_uint,
        ctypes.c_size_t,
        lparam_type,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_size_t),
        use_last_error=True,
    )(("SendMessageTimeoutW", _user32))


_send_num = _send_fn(ctypes.c_ssize_t)
_send_text_in = _send_fn(wt.LPCWSTR)
_send_text_out = _send_fn(wt.LPWSTR)


def _send(fn, hwnd: int, msg: int, wparam: int, lparam) -> int:
    result = ctypes.c_size_t(0)
    if not fn(hwnd, msg, wparam, lparam, SMTO_ABORTIFHUNG, MESSAGE_TIMEOUT_MS, ctypes.byref(result)):
        raise ChopperError(
            Code.TIMEOUT,
            f"SendMessageTimeout failed or timed out (msg=0x{msg:04X})",
            hwnd=hwnd,
            winerror=ctypes.get_last_error(),
        )
    return result.value


def get_text(hwnd: int) -> str:
    length = _send(_send_num, hwnd, win32con.WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(length + 1)
    _send(_send_text_out, hwnd, win32con.WM_GETTEXT, length + 1, buf)
    return buf.value


def set_text(hwnd: int, text: str) -> int:
    return _send(_send_text_in, hwnd, win32con.WM_SETTEXT, 0, text)


def _tell_parent(control: int, *told: int) -> None:
    """What a control reports to its window when a person uses it."""
    for code in told:
        _send(_send_num, win32gui.GetParent(control), win32con.WM_COMMAND, code << 16 | win32gui.GetDlgCtrlID(control) & 0xFFFF, control)


def edited_in_combo(edit: int) -> None:
    """The text box of a combo box was set: without this a save dialog goes on with the name it had."""
    if win32gui.GetClassName(combo := win32gui.GetParent(edit)) == "ComboBox":
        _tell_parent(combo, win32con.CBN_EDITUPDATE, win32con.CBN_EDITCHANGE)


def choose_in_list(combo: int, text: str) -> str | None:
    """Pick an entry of a drop-down list as a user would, its window is told; the entry chosen then, None: no such entry."""
    index = _send(_send_text_in, combo, win32con.CB_FINDSTRINGEXACT, ctypes.c_size_t(-1).value, text)
    if ctypes.c_int(index & 0xFFFFFFFF).value < 0:
        return None
    _send(_send_num, combo, win32con.CB_SHOWDROPDOWN, 0, 0)  # an open list would report its own choice when it closes
    _send(_send_num, combo, win32con.CB_SETCURSEL, index, 0)
    _tell_parent(combo, win32con.CBN_SELENDOK, win32con.CBN_SELCHANGE)
    return text if _send(_send_num, combo, win32con.CB_GETCURSEL, 0, 0) == index else ""


def post_chars(hwnd: int, units: Iterable[int]) -> None:
    for posted, unit in enumerate(units):
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CHAR, unit, 0)
        except win32gui.error as exc:
            raise ChopperError(
                Code.UIA,
                f"PostMessage WM_CHAR failed after {posted} unit(s) were posted; the "
                "control may hold partial text - read it back before any retry",
                hwnd=hwnd,
                posted_units=posted,
            ) from exc


def post_key(hwnd: int, vk: int) -> None:
    win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, vk, 0)
    win32gui.PostMessage(hwnd, win32con.WM_KEYUP, vk, 0)


def post_stroke(hwnd: int, points: list[tuple[int, int]]) -> None:
    """Button down at the first point, moves with the button held, button up at the last (client coords)."""
    xy = [y << 16 | x for x, y in points]
    msgs = [(win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, xy[0])]
    msgs += [(win32con.WM_MOUSEMOVE, win32con.MK_LBUTTON, p) for p in xy[1:]]
    msgs.append((win32con.WM_LBUTTONUP, 0, xy[-1]))
    for posted, (msg, wparam, lparam) in enumerate(msgs):
        try:
            win32gui.PostMessage(hwnd, msg, wparam, lparam)
        except win32gui.error as exc:
            raise ChopperError(Code.UIA, f"PostMessage failed after {posted} mouse message(s); the stroke may be "
                               "partly drawn", hwnd=hwnd, posted=posted) from exc


def msaa_default_action(hwnd: int) -> None:
    import comtypes.client

    comtypes.client.GetModule("oleacc.dll")
    from comtypes.gen.Accessibility import IAccessible

    pacc = ctypes.POINTER(IAccessible)()
    try:
        ctypes.oledll.oleacc.AccessibleObjectFromWindow(
            wt.HWND(hwnd),
            ctypes.c_uint(OBJID_CLIENT),
            ctypes.byref(IAccessible._iid_),
            ctypes.byref(pacc),
        )
        pacc.accDoDefaultAction(CHILDID_SELF)
    except Exception as exc:
        raise ChopperError(
            Code.UIA, f"MSAA accDoDefaultAction failed: {type(exc).__name__}: {exc}", hwnd=hwnd
        ) from exc
