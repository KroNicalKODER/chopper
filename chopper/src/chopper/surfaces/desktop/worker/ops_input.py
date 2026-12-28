"""Physical mouse/keyboard input (SendInput via pywinauto), active input desktop only.

Kept separate from the UIA pattern ops. Windows routes real input only to the active
input desktop, so every op refuses on a named desktop. Real input lands wherever focus
is, so each op brings the target forward and refuses unless it is really foreground.
"""
from __future__ import annotations

import time
from typing import Any

import win32gui
from pywinauto import keyboard, mouse

from ....core.errors import ChopperError, Code
from ....core.result import EVIDENCE_UNPROVEN, err, ok
from ..winapi import desktops
from .ops_uia import MAX_DEPTH, _info, _poll, _resolve, _settled, _window

FOCUS_TIMEOUT = 3.0
KEY_PAUSE = 0.02
GA_ROOTOWNER = 3
BUTTONS = ("left", "right", "middle")
SEND_KEYS_SPECIAL = set("+^%~{}()[]")


def _require_input_desktop() -> None:
    actual = desktops.current_desktop_name()
    active = desktops.active_input_desktop_name()
    if actual != active:
        raise ChopperError(
            Code.UNPROVEN,
            f"physical input only reaches the active input desktop; this session is on {actual!r} "
            f"(active: {active!r}). Start an approved isolated=false session instead.",
            desktop=actual,
            input_desktop=active,
        )


def _root(hwnd: int) -> int:
    return win32gui.GetAncestor(hwnd, GA_ROOTOWNER) if hwnd else 0


def _bring_forward(element, hwnd: int, timeout: float) -> None:
    element.set_focus()
    if not _poll(lambda: _root(win32gui.GetForegroundWindow()) == _root(hwnd), timeout):
        fg = win32gui.GetForegroundWindow()
        raise ChopperError(
            Code.WINDOW,
            "target window did not become foreground; refusing to send input that would land elsewhere",
            hwnd=hwnd,
            foreground_hwnd=fg,
            foreground_title=win32gui.GetWindowText(fg) if fg else "",
        )


def _need_expect(params: dict[str, Any], op: str) -> dict[str, Any]:
    expect = params.get("expect")
    if not isinstance(expect, dict) or not expect:
        raise ChopperError(Code.POLICY, f"{op} requires an 'expect' postcondition; sent input is not proof the UI changed")
    return expect


def _finish(window, expect, data, resolved_by: str, settle_s: float, op: str) -> dict[str, Any]:
    verification = _settled(window, expect, MAX_DEPTH, settle_s)
    data = {**data, "verification": verification}
    if not verification["satisfied"]:
        return err(Code.UIA, f"{op} was sent but the postcondition was not satisfied", data,
                   resolved_by=resolved_by, evidence_level=EVIDENCE_UNPROVEN)
    return ok(data, resolved_by=resolved_by, evidence_level=EVIDENCE_UNPROVEN)


def click(params: dict[str, Any]) -> dict[str, Any]:
    _require_input_desktop()
    expect = _need_expect(params, "click")
    button = params.get("button", "left")
    if button not in BUTTONS:
        return err(Code.POLICY, f"button must be one of {BUTTONS}")
    hwnd = params.get("hwnd")
    window = _window(hwnd)
    query, point = params.get("query"), params.get("point")
    if bool(query) == bool(point):
        return err(Code.POLICY, "pass exactly one of query (element) or point {x, y} (window pixels, as in screenshot)")

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    if query:
        target, resolved_by = _resolve(window, query, MAX_DEPTH)
        rect = target.element_info.rectangle
        if rect.width() <= 0 or rect.height() <= 0:
            return err(Code.UIA, "element has no on-screen rectangle (scrolled out or hidden)",
                       {"element": _info(target)}, resolved_by=resolved_by)
        x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
        details = {"element": _info(target)}
    else:
        try:
            x, y = left + int(point["x"]), top + int(point["y"])
        except (KeyError, TypeError, ValueError):
            return err(Code.POLICY, "point must be {\"x\": int, \"y\": int}")
        resolved_by, details = "window_point", {"point": point}
    if not (left <= x < right and top <= y < bottom):
        return err(Code.POLICY, "click point is outside the target window", {"screen_point": [x, y]})

    _bring_forward(window, hwnd, float(params.get("focus_timeout", FOCUS_TIMEOUT)))
    hit = win32gui.WindowFromPoint((x, y))
    if _root(hit) != _root(hwnd):
        return err(Code.WINDOW, "another window covers the click point; refusing to click it",
                   {"screen_point": [x, y], "covering_hwnd": hit, "covering_title": win32gui.GetWindowText(_root(hit))})

    (mouse.double_click if params.get("double") else mouse.click)(button=button, coords=(x, y))
    return _finish(window, expect, {**details, "screen_point": [x, y], "button": button},
                   f"{resolved_by}+send_input_mouse", float(params.get("settle_s", 0.5)), "click")


def _escape(text: str) -> str:
    return "".join("{%s}" % c if c in SEND_KEYS_SPECIAL else c for c in text.replace("\r\n", "\n"))


def type_keys(params: dict[str, Any]) -> dict[str, Any]:
    _require_input_desktop()
    expect = _need_expect(params, "type_keys")
    text, keys = params.get("text"), params.get("keys")
    if (text is None) == (keys is None) or not isinstance(text if keys is None else keys, str) or not (text or keys):
        return err(Code.POLICY, "pass exactly one non-empty string: text (literal) or keys (send_keys syntax, e.g. ^a{DELETE})")
    hwnd = params.get("hwnd")
    window = _window(hwnd)
    element, resolved_by = window, "window"
    if params.get("query"):
        element, resolved_by = _resolve(window, params["query"], MAX_DEPTH)

    _bring_forward(element, hwnd, float(params.get("focus_timeout", FOCUS_TIMEOUT)))
    pause = float(params.get("pause_s", KEY_PAUSE))
    if text is not None:
        keyboard.send_keys(_escape(text), pause=pause, with_spaces=True, with_tabs=True, with_newlines=True,
                           vk_packet=True)
        sent = {"mode": "text", "chars": len(text)}
    else:
        keyboard.send_keys(keys, pause=pause, vk_packet=True)
        sent = {"mode": "keys", "length": len(keys)}
    details = {"element": _info(element) if element is not window else None, "sent": sent}
    return _finish(window, expect, details, f"{resolved_by}+send_input_keyboard",
                   float(params.get("settle_s", 0.5)), "type_keys")
