from __future__ import annotations

from typing import Any

PROTOCOL_VERSION = 2

ENV_EXPECTED_DESKTOP = "CHOPPER_EXPECTED_DESKTOP"
ENV_RUN_DIR = "CHOPPER_RUN_DIR"
ENV_SESSION_ID = "CHOPPER_SESSION_ID"
ENV_HANDOVER = "CHOPPER_WORKER_HANDOVER"  # "1": when the controller lets go, stay until the user closes the screen


def close_event_name(desktop: str) -> str:
    """Named event a worker waits on; the Chopper app sets it when the user closes that screen."""
    return f"Local\\Chopper_close_{desktop}"


class Op:
    PING = "ping"
    LIST_WINDOWS = "list_windows"
    LAUNCH_APP = "launch_app"
    CLOSE_WINDOW = "close_window"
    GET_UI_TREE = "get_ui_tree"
    SCREENSHOT = "screenshot"
    SET_VALUE = "set_value"
    INVOKE = "invoke"
    WAIT_FOR_ELEMENT = "wait_for_element"
    POST_TEXT = "post_text"
    POST_STROKE = "post_stroke"
    SET_CONTROL_TEXT = "set_control_text"
    TOGGLE_CONTROL = "toggle_control"
    FIND_ELEMENTS = "find_elements"
    FIND_NEAR = "find_near"
    SELECT_ITEM = "select_item"
    CLICK = "click"
    TYPE_KEYS = "type_keys"
    STATE_HASH = "state_hash"
    SHUTDOWN = "shutdown"
    DETACH = "detach"  # the controller is done; hand the screen to the user
    LIVE_RESUME = "live_resume"  # live screen: the user said continue after a pause
    LIVE_STOP = "live_stop"  # live screen: the user said stop


ALL_OPS = frozenset(
    v for k, v in vars(Op).items() if not k.startswith("_") and isinstance(v, str)
)

# Structured element query keys accepted by UIA ops. "ref" (from find_elements) wins when present.
QUERY_KEYS = ("ref", "hwnd", "name", "control_type", "automation_id")


def request(req_id: str, op: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "id": req_id,
        "op": op,
        "params": params or {},
    }


def response(req_id: str, op: str, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "response",
        "id": req_id,
        "op": op,
        "result": result,
    }


def handshake(
    ok_: bool,
    pid: int,
    actual_desktop: str,
    expected_desktop: str,
    detail: str = "",
) -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "handshake",
        "ok": ok_,
        "pid": pid,
        "actual_desktop": actual_desktop,
        "expected_desktop": expected_desktop,
        "detail": detail,
    }
