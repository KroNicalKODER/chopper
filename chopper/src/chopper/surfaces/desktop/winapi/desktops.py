"""Named-desktop primitives, ported verbatim from the Phase 0/1 probes.

A Win32 named desktop is an isolation convenience, not a security boundary.
Never call SetThreadDesktop or SwitchDesktop here.
"""
from __future__ import annotations

import ctypes

import win32process

from ....core.errors import ChopperError, Code
from ....core.paths import DESKTOPS_CHANGED

GENERIC_ALL = 0x10000000
UOI_NAME = 2
DEFAULT_DESKTOP = "Default"

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.GetThreadDesktop.argtypes = [ctypes.c_ulong]
_user32.GetThreadDesktop.restype = ctypes.c_void_p
_user32.GetUserObjectInformationW.argtypes = [
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_void_p,
    ctypes.c_uint,
    ctypes.POINTER(ctypes.c_uint),
]
_user32.GetUserObjectInformationW.restype = ctypes.c_bool
_user32.CreateDesktopW.argtypes = [
    ctypes.c_wchar_p,
    ctypes.c_wchar_p,
    ctypes.c_void_p,
    ctypes.c_uint,
    ctypes.c_uint,
    ctypes.c_void_p,
]
_user32.CreateDesktopW.restype = ctypes.c_void_p
_user32.OpenDesktopW.argtypes = [
    ctypes.c_wchar_p,
    ctypes.c_uint,
    ctypes.c_bool,
    ctypes.c_uint,
]
_user32.OpenDesktopW.restype = ctypes.c_void_p
_user32.CloseDesktop.argtypes = [ctypes.c_void_p]
_user32.CloseDesktop.restype = ctypes.c_bool
_user32.OpenInputDesktop.argtypes = [ctypes.c_uint, ctypes.c_bool, ctypes.c_uint]
_user32.OpenInputDesktop.restype = ctypes.c_void_p
_kernel32.GetCurrentThreadId.restype = ctypes.c_ulong
_ENUM_PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
_user32.EnumDesktopWindows.argtypes = [ctypes.c_void_p, _ENUM_PROC, ctypes.c_void_p]
_user32.EnumDesktopWindows.restype = ctypes.c_bool
DESKTOP_READOBJECTS = 0x0001
DESKTOP_ENUMERATE = 0x0040


def desktop_name_for_handle(hdesk: int) -> str:
    needed = ctypes.c_uint(0)
    _user32.GetUserObjectInformationW(hdesk, UOI_NAME, None, 0, ctypes.byref(needed))
    if not needed.value:
        raise ctypes.WinError(ctypes.get_last_error())
    buf = ctypes.create_unicode_buffer(needed.value // ctypes.sizeof(ctypes.c_wchar) + 2)
    if not _user32.GetUserObjectInformationW(
        hdesk, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.value


def current_desktop_name() -> str:
    hdesk = _user32.GetThreadDesktop(_kernel32.GetCurrentThreadId())
    if not hdesk:
        raise ctypes.WinError(ctypes.get_last_error())
    return desktop_name_for_handle(hdesk)


def window_desktop_name(hwnd: int) -> str | None:
    """Desktop of the thread owning hwnd, or None when it cannot be queried."""
    try:
        tid, _pid = win32process.GetWindowThreadProcessId(hwnd)
        hdesk = _user32.GetThreadDesktop(tid)
        if not hdesk:
            return None
        return desktop_name_for_handle(hdesk)
    except Exception:
        return None


def active_input_desktop_name() -> str | None:
    hdesk = _user32.OpenInputDesktop(0, False, GENERIC_ALL)
    if not hdesk:
        return None
    try:
        return desktop_name_for_handle(hdesk)
    finally:
        _user32.CloseDesktop(hdesk)


def create_desktop(name: str) -> int:
    """Create the named desktop, or open it if it already exists."""
    ctypes.set_last_error(0)
    hdesk = _user32.CreateDesktopW(name, None, None, 0, GENERIC_ALL, None)
    if not hdesk:
        create_err = ctypes.get_last_error()
        hdesk = _user32.OpenDesktopW(name, 0, False, GENERIC_ALL)
        if not hdesk:
            raise ChopperError(
                Code.DESKTOP,
                f"could not create or open desktop {name!r}",
                windows_error=create_err,
            )
    try:
        DESKTOPS_CHANGED.touch()
    except OSError:
        pass  # the app's own look finds it
    return int(hdesk)


def close_desktop(hdesk: int | None) -> bool:
    if not hdesk:
        return True
    ctypes.set_last_error(0)
    return bool(_user32.CloseDesktop(hdesk))


def desktop_windows(name: str) -> set[int]:
    """Top-level window handles on another desktop (read-only access), e.g. the user's Default desktop; empty if denied."""
    hdesk = _user32.OpenDesktopW(name, 0, False, DESKTOP_READOBJECTS | DESKTOP_ENUMERATE)
    if not hdesk:
        return set()
    found: set[int] = set()
    callback = _ENUM_PROC(lambda hwnd, _: found.add(int(hwnd)) or True)
    try:
        _user32.EnumDesktopWindows(hdesk, callback, None)
    finally:
        _user32.CloseDesktop(hdesk)
    return found
