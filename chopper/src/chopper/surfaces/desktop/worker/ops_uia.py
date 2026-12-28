"""UIA inspection and pattern operations.

UIA patterns are not physical input. set_value is not typing and invoke is not
a mouse click; click_input/type_keys remain unproven on a named desktop and are
deliberately absent. post_text/set_control_text are window-message based
(WM_CHAR/WM_SETTEXT), readback-verified, and not physical input either; post_stroke
posts mouse messages to a canvas and is verified by a pixel diff.
"""
from __future__ import annotations

import struct
import time
from typing import Any, Callable

import win32con
import win32gui
from PIL import ImageChops
from pywinauto import Application

from ....core.errors import ChopperError, Code
from ....core.result import EVIDENCE_UNPROVEN, EVIDENCE_VERIFIED, err, ok
from ..winapi import capture, messages, process
from . import discovery

MAX_DEPTH = 8
MAX_CANDIDATES = 8
WAIT_INTERVAL = 0.4
SETTLE_LOOK_S = 0.05
READBACK_TIMEOUT = 3.0
TEXT_CONTROL_TYPES = {"Edit", "Document"}
TOGGLE_STATES = {0, 1, 2}
MAX_TOGGLES = 2

# (executable, element class) pairs with recorded evidence per action path; everything else is unproven.
VERIFIED_TARGETS = {
    "wm_char": {("notepad.exe", "RichEditD2DPT")},
    "wm_settext": {("charmap.exe", "RICHEDIT50W")},
    "wm_mouse_stroke": {("python3.13.exe", "ChopperCanvas")},  # shortcut: the venv's interpreter name; re-verify on a Python upgrade
    "uia_toggle_pattern": {("charmap.exe", "Button")},
    "msaa_default_action": set(),  # no state-changing MSAA evidence yet
}


def _window(hwnd: int):
    if not isinstance(hwnd, int):
        raise ChopperError(Code.WINDOW, "hwnd must be an integer")
    app = Application(backend="uia").connect(handle=hwnd)
    window = app.window(handle=hwnd)
    window.wait("exists", timeout=10)
    return window


def _lines(text: str | None) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _info(wrapper) -> dict[str, Any]:
    info = wrapper.element_info
    try:
        rect = info.rectangle
        bounds = [rect.left, rect.top, rect.right, rect.bottom]
    except Exception:
        bounds = None
    return {
        "name": info.name,
        "control_type": info.control_type,
        "automation_id": info.automation_id,
        "class_name": info.class_name,
        "handle": int(info.handle) if info.handle else None,
        "rect": bounds,
    }


def _walk(wrapper, depth: int):
    yield wrapper
    if depth <= 0:
        return
    try:
        children = wrapper.children()
    except Exception:
        return
    for child in children:
        yield from _walk(child, depth - 1)


def _candidates(window, depth: int) -> list[dict[str, Any]]:
    out = []
    for wrapper in _walk(window, depth):
        info = _info(wrapper)
        if info["name"] or info["automation_id"]:
            out.append(info)
        if len(out) >= MAX_CANDIDATES:
            break
    return out


def _resolve(window, query: dict[str, Any], depth: int) -> tuple[Any, str]:
    """A ref from find_elements wins; otherwise automation_id, then name + control_type, then fuzzy name."""
    if query.get("ref"):
        return discovery.resolve_ref(window, str(query["ref"])), "ref"
    automation_id = query.get("automation_id")
    name = query.get("name")
    control_type = query.get("control_type")

    if not any((automation_id, name, control_type)):
        raise ChopperError(
            Code.UIA, "query needs at least automation_id, name, or control_type"
        )

    wrappers = list(_walk(window, depth))

    def matches_type(wrapper) -> bool:
        return not control_type or wrapper.element_info.control_type == control_type

    if automation_id:
        for wrapper in wrappers:
            if wrapper.element_info.automation_id == automation_id and matches_type(wrapper):
                return wrapper, "uia_automation_id"

    if name:
        for wrapper in wrappers:
            if wrapper.element_info.name == name and matches_type(wrapper):
                return wrapper, "uia_name_exact"
        lowered = name.strip().lower()
        for wrapper in wrappers:
            if (wrapper.element_info.name or "").strip().lower() == lowered and matches_type(
                wrapper
            ):
                return wrapper, "uia_name_casefold"
        for wrapper in wrappers:
            if lowered in (wrapper.element_info.name or "").lower() and matches_type(wrapper):
                return wrapper, "uia_name_fuzzy"

    if control_type and not name and not automation_id:
        for wrapper in wrappers:
            if matches_type(wrapper):
                return wrapper, "uia_control_type"

    raise ChopperError(
        Code.UIA,
        "no element matched the query",
        query=query,
        candidates=_candidates(window, depth),
    )


def get_ui_tree(params: dict[str, Any]) -> dict[str, Any]:
    """Node count + whether the tree changed since the last call. debug=true adds an
    outline of an agent-chosen range (start_ref/depth/max_nodes), capped. No disk writes."""
    window = _window(params.get("hwnd"))
    summary = discovery.tree_summary(
        window,
        debug=bool(params.get("debug", False)),
        start_ref=str(params.get("start_ref") or "0"),
        depth=params.get("depth", 3),
        max_nodes=params.get("max_nodes", 60),
    )
    return ok({"hwnd": params.get("hwnd"), "title": window.window_text(), **summary},
              resolved_by="uia_tree_bfs")


def state_hash(params: dict[str, Any]) -> dict[str, Any]:
    """Hash over every visible window on this desktop: names, values, toggle/selection states.
    With hwnd + fields: only that window's field values and states."""
    from .ops_windows import _enumerate
    if params.get("hwnd"):
        return ok({"hash": discovery.state_hash([int(params["hwnd"])], _window, bool(params.get("fields")))},
                  resolved_by="uia_state_hash")
    hwnds = sorted(w["hwnd"] for w in _enumerate() if w["visible"])
    return ok({"hash": discovery.state_hash(hwnds, _window)}, resolved_by="uia_state_hash")


def find_elements(params: dict[str, Any]) -> dict[str, Any]:
    keywords = params.get("keywords")
    if not isinstance(keywords, list) or not keywords or not all(isinstance(k, str) and k.strip() for k in keywords):
        return err(Code.POLICY, "keywords must be a non-empty list of non-empty strings")
    page = int(params.get("page", 1))
    if page < 1:
        return err(Code.POLICY, "page must be >= 1")
    window = _window(params.get("hwnd"))
    return ok(discovery.find(window, [k.strip() for k in keywords], page), resolved_by="uia_tree_bfs")


def find_near(params: dict[str, Any]) -> dict[str, Any]:
    ref = params.get("ref")
    if not isinstance(ref, str) or not ref:
        return err(Code.POLICY, "ref must be a ref string from find_elements")
    keywords = params.get("keywords") or None
    if keywords is not None and not all(isinstance(k, str) for k in keywords):
        return err(Code.POLICY, "keywords must be a list of strings")
    window = _window(params.get("hwnd"))
    limit = params.get("limit")
    return ok(discovery.near(window, ref, keywords, params.get("control_type"),
                             int(limit) if limit is not None else None), resolved_by="uia_tree_near")


def select_item(params: dict[str, Any]) -> dict[str, Any]:
    """UIA SelectionItemPattern.Select with a mandatory postcondition, like invoke."""
    expect = params.get("expect")
    if not isinstance(expect, dict) or not expect:
        return err(Code.POLICY, "select_item requires an 'expect' postcondition; Select() is not proof the UI changed")
    depth = min(int(params.get("depth", MAX_DEPTH)), MAX_DEPTH)
    window = _window(params.get("hwnd"))
    target, resolved_by = _resolve(window, params.get("query") or {}, depth)
    resolved_by = f"{resolved_by}+uia_selection_item_pattern"
    try:
        target.iface_selection_item.Select()
    except Exception as exc:
        return err(Code.UIA, f"target does not support SelectionItemPattern.Select: {type(exc).__name__}: {exc}",
                   {"element": _info(target)}, resolved_by=resolved_by, evidence_level=EVIDENCE_UNPROVEN)
    verification = _settled(window, expect, depth, float(params.get("settle_s", 0.8)))
    data = {"element": _info(target), "verification": verification}
    if not verification["satisfied"]:
        return err(Code.UIA, "select completed but the postcondition was not satisfied", data,
                   resolved_by=resolved_by, evidence_level=EVIDENCE_UNPROVEN)
    return ok(data, resolved_by=resolved_by, evidence_level=EVIDENCE_UNPROVEN)


def set_value(params: dict[str, Any]) -> dict[str, Any]:
    hwnd = params.get("hwnd")
    value = params.get("value")
    if not isinstance(value, str):
        return err(Code.UIA, "value must be a string")
    depth = min(int(params.get("depth", MAX_DEPTH)), MAX_DEPTH)

    window = _window(hwnd)
    target, resolved_by = _resolve(window, params.get("query") or {}, depth)

    try:
        pattern = target.iface_value
    except Exception as exc:
        return err(
            Code.UIA,
            f"target does not expose a UIA ValuePattern: {type(exc).__name__}: {exc}",
            {"element": _info(target)},
            resolved_by=resolved_by,
        )

    if pattern.CurrentIsReadOnly:
        return err(
            Code.UIA,
            "UIA ValuePattern is read-only on this element",
            {"element": _info(target)},
            resolved_by=resolved_by,
        )

    if _is_table_cell(target):
        return _type_into_cell(target, pattern, value, hwnd, resolved_by)
    if (own := target.element_info.handle) and win32gui.GetClassName(int(own)) == "ComboBox" and (
            win32gui.GetWindowLong(int(own), win32con.GWL_STYLE) & 3 == win32con.CBS_DROPDOWNLIST):
        # SetValue changes what it shows and reads back, not what is chosen
        chosen = messages.choose_in_list(int(own), value)
        if chosen != value:
            return err(Code.UIA, "the list has no such entry" if chosen is None else "the list did not take the entry",
                       {"element": _info(target), "expected": value}, resolved_by=f"{resolved_by}+cb_setcursel")
        return ok({"element": _info(target), "value": value, "verified_by": "list_selection"},
                  resolved_by=f"{resolved_by}+cb_setcursel")

    pattern.SetValue(value)
    if own:
        messages.edited_in_combo(int(own))
    time.sleep(0.3)
    observed = pattern.CurrentValue
    if _lines(observed) != _lines(value):  # RichEdit (Notepad) stores every line break as a lone CR
        return err(
            Code.UIA,
            "ValuePattern readback did not match the requested value",
            {"expected": value, "observed": observed, "element": _info(target)},
            resolved_by=resolved_by,
        )

    return ok(
        {"element": _info(target), "value": observed, "verified_by": "value_pattern_readback"},
        resolved_by=resolved_by,
    )


def _is_table_cell(target) -> bool:
    if target.element_info.control_type != "DataItem":
        return False
    try:
        return bool(target.iface_grid_item and target.iface_selection_item)
    except Exception:
        return False


def _type_into_cell(target, pattern, value: str, hwnd: int, resolved_by: str) -> dict[str, Any]:
    """Select, characters, Enter, as window messages. Excel accepts SetValue on a cell and repeats the text when asked, but
    never enters it; after typed text the cell's value is what the app really holds."""
    resolved_by = f"{resolved_by}+wm_char_cell"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        return err(Code.POLICY, "a table cell takes one line of printable text", resolved_by=resolved_by)
    grid = target
    while grid is not None and (not grid.element_info.handle or int(grid.element_info.handle) == hwnd):
        grid = grid.parent()
    if grid is None:
        return err(Code.UIA, "the table has no window of its own to type into", {"element": _info(target)}, resolved_by=resolved_by)
    own = int(grid.element_info.handle)
    before = pattern.CurrentValue or ""
    target.iface_selection_item.Select()
    if value:
        data = value.encode("utf-16-le")
        messages.post_chars(own, struct.unpack(f"<{len(data) // 2}H", data))
    messages.post_key(own, win32con.VK_DELETE)  # drops a suggested ending (or, for an empty value, the content)
    if value:
        messages.post_key(own, win32con.VK_RETURN)
    seen = {"text": before}

    def entered() -> bool:
        seen["text"] = pattern.CurrentValue or ""
        return seen["text"] == value or bool(value) and seen["text"] not in ("", before)

    details = {"element": _info(target)}
    if not _poll(entered, READBACK_TIMEOUT):
        return err(Code.UIA, "the text was typed into the cell but the cell does not hold it",
                   {**details, "expected": value, "observed": seen["text"]}, resolved_by=resolved_by)
    shown = {} if seen["text"] == value else {"note": "the app keeps the entry in its own form (a date, a number), see value"}
    return ok({**details, "value": seen["text"], "verified_by": "cell_value_after_typing", **shown}, resolved_by=resolved_by)


def _settled(window, expect: dict[str, Any], depth: int, settle_s: float) -> dict[str, Any]:
    """The postcondition as soon as it holds, else as it is after settle_s. The action is done by now: whatever goes wrong
    here is an unmet postcondition, never an error that reads as if nothing had happened."""
    deadline = time.monotonic() + settle_s
    hwnd = next(c["handle"] for c in window.criteria if "handle" in c)
    while True:
        last = time.monotonic() >= deadline
        closed = not win32gui.IsWindowVisible(hwnd)
        try:
            verification = _check_expectation(window, expect, depth)
        except Exception as exc:  # the control is not there (yet)
            if isinstance(exc, ChopperError) and exc.code == Code.POLICY:
                raise
            absent = isinstance(exc, ChopperError) and ("candidates" in exc.details or exc.message.startswith("ref is stale"))
            verification = {"satisfied": expect.get("exists") is False and (closed or absent), "expected": expect,
                            "observed": "the window has closed" if closed else "not found" if absent else f"{type(exc).__name__}: {exc}"}
        if verification["satisfied"] or last:
            return verification
        time.sleep(SETTLE_LOOK_S)


def _check_expectation(window, expect: dict[str, Any], depth: int) -> dict[str, Any]:
    if "title_contains" in expect:
        observed = window.window_text()
        return {
            "satisfied": str(expect["title_contains"]).casefold() in observed.casefold(),
            "property": "window_title",
            "expected": expect["title_contains"],
            "observed": observed,
            "resolved_by": "window_text",
        }
    target, resolved_by = _resolve(window, expect.get("query") or {}, depth)
    if "name_equals" in expect:
        observed = target.element_info.name
        return {
            "satisfied": observed == expect["name_equals"],
            "property": "name",
            "expected": expect["name_equals"],
            "observed": observed,
            "resolved_by": resolved_by,
        }
    if "value_equals" in expect:
        observed = target.iface_value.CurrentValue
        return {
            "satisfied": observed == expect["value_equals"],
            "property": "value",
            "expected": expect["value_equals"],
            "observed": observed,
            "resolved_by": resolved_by,
        }
    if "value_contains" in expect:
        observed = target.iface_value.CurrentValue
        return {
            "satisfied": str(expect["value_contains"]) in observed,
            "property": "value",
            "expected_contains_length": len(str(expect["value_contains"])),
            "observed_length": len(observed),
            "resolved_by": resolved_by,
        }
    if "toggle_state_equals" in expect:
        observed = int(target.iface_toggle.CurrentToggleState)
        return {
            "satisfied": observed == expect["toggle_state_equals"],
            "property": "toggle_state",
            "expected": expect["toggle_state_equals"],
            "observed": observed,
            "resolved_by": resolved_by,
        }
    if "exists" in expect:
        similar = expect["exists"] is False and resolved_by == "uia_name_fuzzy"  # "Save" is gone, "Save as type" is not it
        return {
            "satisfied": bool(expect["exists"]) or similar,
            "property": "exists",
            "expected": expect["exists"],
            "observed": not similar,
            "resolved_by": resolved_by,
        }
    raise ChopperError(
        Code.POLICY,
        "expect needs one of title_contains, name_equals, value_equals, value_contains, "
        "toggle_state_equals, or exists",
    )


def invoke(params: dict[str, Any]) -> dict[str, Any]:
    hwnd = params.get("hwnd")
    expect = params.get("expect")
    if not isinstance(expect, dict) or not expect:
        return err(
            Code.POLICY,
            "invoke requires an 'expect' postcondition; a successful Invoke() call is "
            "not proof the UI changed",
        )
    depth = min(int(params.get("depth", MAX_DEPTH)), MAX_DEPTH)

    window = _window(hwnd)
    target, resolved_by = _resolve(window, params.get("query") or {}, depth)

    level = None
    try:
        pattern = target.iface_invoke
    except Exception as exc:
        if not params.get("msaa_fallback", False):
            return err(
                Code.UIA,
                f"target does not expose a UIA InvokePattern: {type(exc).__name__}: {exc}",
                {"element": _info(target), "hint": "retry with msaa_fallback=true"},
                resolved_by=resolved_by,
            )
        action = "msaa_default_action"
        level = _level(action, target)
        try:
            messages.msaa_default_action(_own_hwnd(target, hwnd))
        except ChopperError as failure:
            return _refused(failure, f"{resolved_by}+{action}", level)
    else:
        action = "uia_invoke_pattern"
        pattern.Invoke()
    verification = _settled(window, expect, depth, float(params.get("settle_s", 0.5)))
    data = {"element": _info(target), "verification": verification}
    if not verification["satisfied"]:
        return err(
            Code.UIA,
            "invoke completed but the postcondition was not satisfied",
            data,
            resolved_by=f"{resolved_by}+{action}",
            evidence_level=level,
        )
    return ok(data, resolved_by=f"{resolved_by}+{action}", evidence_level=level)


def _level(action: str, target) -> str:
    info = target.element_info
    try:
        exe = process.image_name(int(info.process_id))
    except Exception:
        exe = ""
    pair = (exe, info.class_name)
    return EVIDENCE_VERIFIED if pair in VERIFIED_TARGETS[action] else EVIDENCE_UNPROVEN


def _refused(failure: ChopperError, resolved_by: str, level: str) -> dict[str, Any]:
    return err(failure.code, failure.message, failure.details, resolved_by=resolved_by, evidence_level=level)


def _own_hwnd(target, window_hwnd: int) -> int:
    handle = target.element_info.handle
    if not handle or int(handle) == window_hwnd:
        raise ChopperError(
            Code.UIA,
            "element has no own native HWND; message-based tools need a windowed "
            "control - pick a descendant with a non-null 'handle' from get_ui_tree",
            element=_info(target),
        )
    return int(handle)


def _text_target(window, params: dict[str, Any]) -> tuple[Any, str]:
    depth = min(int(params.get("depth", MAX_DEPTH)), MAX_DEPTH)
    return _resolve(window, params.get("query") or {}, depth)


def _text_hwnd(target, hwnd: int) -> int:
    own = _own_hwnd(target, hwnd)
    if target.element_info.control_type not in TEXT_CONTROL_TYPES:
        raise ChopperError(
            Code.UIA,
            f"element control_type must be one of {sorted(TEXT_CONTROL_TYPES)}; "
            "refusing to rewrite a label or other non-text control",
            element=_info(target),
        )
    return own


def _read_text(target, own_hwnd: int) -> tuple[str, str]:
    try:
        return target.iface_value.CurrentValue, "uia_value_readback"
    except Exception:
        pass
    try:
        return target.iface_text.DocumentRange.GetText(-1), "uia_text_readback"
    except Exception:
        pass
    return messages.get_text(own_hwnd), "wm_gettext_readback"


def _poll(check: Callable[[], bool], timeout: float) -> bool:
    deadline = time.time() + timeout
    while True:
        if check():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(WAIT_INTERVAL)


def post_text(params: dict[str, Any]) -> dict[str, Any]:
    hwnd = params.get("hwnd")
    text = params.get("text")
    if not isinstance(text, str) or not text:
        return err(Code.UIA, "text must be a non-empty string")
    # Modern Notepad ignores WM_CHAR '\r'/'\n' (Enter is a WM_KEYDOWN there), so no control chars.
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
        return err(
            Code.POLICY,
            "post_text sends printable text only; newline, tab and other control "
            "characters are rejected (use set_value or set_control_text for multi-line text)",
        )
    timeout = float(params.get("readback_timeout", READBACK_TIMEOUT))

    window = _window(hwnd)
    target, resolved_by = _text_target(window, params)
    resolved_by = f"{resolved_by}+wm_char"
    level = _level("wm_char", target)

    data = text.encode("utf-16-le")
    units = struct.unpack(f"<{len(data) // 2}H", data)  # non-BMP -> surrogate pair
    seen = {"text": "", "via": ""}
    try:
        own = _text_hwnd(target, hwnd)
        before = _read_text(target, own)[0].count(text)
        messages.post_chars(own, units)

        def landed() -> bool:
            seen["text"], seen["via"] = _read_text(target, own)
            return seen["text"].count(text) > before

        landed_ok = _poll(landed, timeout)
    except ChopperError as failure:
        return _refused(failure, resolved_by, level)

    details = {"element": _info(target), "element_hwnd": own, "posted_units": len(units)}
    if not landed_ok:
        return err(
            Code.UIA,
            "WM_CHAR was posted but readback did not contain the text; the control may "
            "not honor posted WM_CHAR",
            {**details, "readback_chars": len(seen["text"]), "readback_via": seen["via"]},
            resolved_by=resolved_by,
            evidence_level=level,
        )
    return ok(
        {**details, "readback_chars": len(seen["text"]), "verified_by": seen["via"]},
        resolved_by=resolved_by,
        evidence_level=level,
    )


def set_control_text(params: dict[str, Any]) -> dict[str, Any]:
    hwnd = params.get("hwnd")
    text = params.get("text")
    if not isinstance(text, str):
        return err(Code.UIA, "text must be a string")
    timeout = float(params.get("readback_timeout", READBACK_TIMEOUT))

    window = _window(hwnd)
    target, resolved_by = _text_target(window, params)
    resolved_by = f"{resolved_by}+wm_settext"
    level = _level("wm_settext", target)

    seen = {"text": ""}
    try:
        own = _text_hwnd(target, hwnd)
        messages.set_text(own, text)
        messages.edited_in_combo(own)

        def matched() -> bool:
            seen["text"] = messages.get_text(own)
            return seen["text"] == text

        matched_ok = _poll(matched, timeout)
    except ChopperError as failure:
        return _refused(failure, resolved_by, level)

    details = {"element": _info(target), "element_hwnd": own}
    if not matched_ok:
        return err(
            Code.UIA,
            "WM_GETTEXT readback did not match exactly; the app may re-validate the text",
            {**details, "expected_length": len(text), "observed_length": len(seen["text"])},
            resolved_by=resolved_by,
            evidence_level=level,
        )
    return ok(
        {**details, "length": len(text), "verified_by": "wm_gettext_exact"},
        resolved_by=resolved_by,
        evidence_level=level,
    )


def post_stroke(params: dict[str, Any]) -> dict[str, Any]:
    points = params.get("points")
    if not isinstance(points, list) or len(points) < 2 or not all(
            isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, int) for v in p) for p in points):
        return err(Code.POLICY, "points must be a list of at least 2 [x, y] integer pairs (element client coords)")
    timeout = float(params.get("readback_timeout", READBACK_TIMEOUT))
    window = _window(params.get("hwnd"))
    target, resolved_by = _text_target(window, params)
    resolved_by = f"{resolved_by}+wm_mouse"
    level = _level("wm_mouse_stroke", target)
    try:
        own = _own_hwnd(target, params.get("hwnd"))
        _, _, width, height = win32gui.GetClientRect(own)
        outside = [p for p in points if not (0 <= p[0] < width and 0 <= p[1] < height)]
        if outside:
            raise ChopperError(Code.POLICY, "points outside the element's client area", size=[width, height],
                               outside=outside[:5])
        before = capture.grab(own)
        messages.post_stroke(own, [tuple(p) for p in points])
        seen = {"changed": 0}

        def drawn() -> bool:
            diff = ImageChops.difference(before, capture.grab(own)).convert("L")
            seen["changed"] = sum(diff.point(lambda v: 255 if v else 0).histogram()[255:])
            return seen["changed"] > 0

        drawn_ok = _poll(drawn, timeout)
    except ChopperError as failure:
        return _refused(failure, resolved_by, level)
    details = {"element": _info(target), "element_hwnd": own, "points": len(points), "size": [width, height],
               "changed_pixels": seen["changed"]}
    if not drawn_ok:
        return err(Code.UIA, "mouse messages were posted but no pixel of the element changed; the control may "
                   "ignore posted mouse input", details, resolved_by=resolved_by, evidence_level=level)
    return ok({**details, "verified_by": "printwindow_pixel_diff"}, resolved_by=resolved_by, evidence_level=level)


def toggle_control(params: dict[str, Any]) -> dict[str, Any]:
    hwnd = params.get("hwnd")
    expect_state = params.get("expect_state")
    if expect_state is not None and expect_state not in TOGGLE_STATES:
        return err(Code.POLICY, "expect_state must be 0 (Off), 1 (On), 2 (Indeterminate) or null")
    timeout = float(params.get("readback_timeout", READBACK_TIMEOUT))
    depth = min(int(params.get("depth", MAX_DEPTH)), MAX_DEPTH)

    window = _window(hwnd)
    target, resolved_by = _resolve(window, params.get("query") or {}, depth)
    resolved_by = f"{resolved_by}+uia_toggle_pattern"
    level = _level("uia_toggle_pattern", target)
    try:
        pattern = target.iface_toggle
    except Exception as exc:
        return err(
            Code.UIA,
            f"target does not expose a UIA TogglePattern: {type(exc).__name__}: {exc}",
            {"element": _info(target)},
            resolved_by=resolved_by,
            evidence_level=level,
        )

    def state() -> int:
        return int(pattern.CurrentToggleState)

    before = state()
    states = [before]
    while len(states) <= MAX_TOGGLES and (
        len(states) == 1 if expect_state is None else states[-1] != expect_state
    ):
        prev = states[-1]
        pattern.Toggle()
        changed = _poll(lambda: state() != prev, timeout)
        states.append(state())
        if not changed:
            return err(
                Code.UIA,
                "Toggle() was called but ToggleState did not change",
                {"element": _info(target), "before": before, "states": states},
                resolved_by=resolved_by,
                evidence_level=level,
            )

    after = states[-1]
    if expect_state is not None and after != expect_state:
        return err(
            Code.UIA,
            "expect_state not reachable",
            {"element": _info(target), "before": before, "states": states},
            resolved_by=resolved_by,
            evidence_level=level,
        )
    return ok(
        {
            "element": _info(target),
            "before": before,
            "after": after,
            "toggles": len(states) - 1,
            "states": states,
        },
        resolved_by=resolved_by,
        evidence_level=level,
    )


def wait_for_element(params: dict[str, Any]) -> dict[str, Any]:
    hwnd = params.get("hwnd")
    query = params.get("query") or {}
    timeout = float(params.get("timeout", 15.0))
    depth = min(int(params.get("depth", MAX_DEPTH)), MAX_DEPTH)

    window = _window(hwnd)
    deadline = time.time() + timeout
    last: ChopperError | None = None
    while True:
        try:
            target, resolved_by = _resolve(window, query, depth)
            return ok(
                {"element": _info(target), "waited_ms": int((timeout - (deadline - time.time())) * 1000)},
                resolved_by=resolved_by,
            )
        except ChopperError as exc:
            last = exc
        if time.time() >= deadline:
            break
        time.sleep(WAIT_INTERVAL)

    return err(
        Code.TIMEOUT,
        f"element did not appear within {timeout}s",
        {"query": query, "candidates": (last.details.get("candidates") if last else [])},
        resolved_by="uia_poll",
    )
