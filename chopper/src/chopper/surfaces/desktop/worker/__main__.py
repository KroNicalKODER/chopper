"""Desktop worker: verifies its own desktop, then serves JSONL ops.

Launched by the controller with CreateProcess + STARTUPINFO.lpDesktop. It must
never trust the requested desktop name; it checks the one it actually got.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback

import win32event

from ....core.errors import ChopperError, Code
from ....core.result import Timer, err, err_from, stamp
from .. import ipc
from ..protocol import (ENV_EXPECTED_DESKTOP, ENV_HANDOVER, ENV_RUN_DIR, ENV_SESSION_ID, Op, close_event_name,
                        handshake, response)
from ..winapi import desktops, process
from . import discovery, live_guard, ops_capture, ops_input, ops_uia, ops_windows

RUN_DIR_OPS = {Op.SCREENSHOT}
READ_OPS = {Op.LIST_WINDOWS, Op.GET_UI_TREE, Op.FIND_ELEMENTS, Op.FIND_NEAR, Op.WAIT_FOR_ELEMENT, Op.SCREENSHOT,
            Op.STATE_HASH}  # allowed while paused on the live screen; they do not touch the user's apps

HANDLERS = {
    Op.LIST_WINDOWS: ops_windows.list_windows,
    Op.LAUNCH_APP: ops_windows.launch_app,
    Op.CLOSE_WINDOW: ops_windows.close_window,
    Op.GET_UI_TREE: ops_uia.get_ui_tree,
    Op.SET_VALUE: ops_uia.set_value,
    Op.INVOKE: ops_uia.invoke,
    Op.WAIT_FOR_ELEMENT: ops_uia.wait_for_element,
    Op.POST_TEXT: ops_uia.post_text,
    Op.POST_STROKE: ops_uia.post_stroke,
    Op.SET_CONTROL_TEXT: ops_uia.set_control_text,
    Op.TOGGLE_CONTROL: ops_uia.toggle_control,
    Op.FIND_ELEMENTS: ops_uia.find_elements,
    Op.FIND_NEAR: ops_uia.find_near,
    Op.SELECT_ITEM: ops_uia.select_item,
    Op.SCREENSHOT: ops_capture.screenshot,
    Op.CLICK: ops_input.click,
    Op.TYPE_KEYS: ops_input.type_keys,
    Op.STATE_HASH: ops_uia.state_hash,
}


def _claim_stdout():
    """Keep fd 1 private for IPC; send every stray print to stderr."""
    channel = os.fdopen(os.dup(1), "wb", 0)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return channel


def main() -> int:
    channel = _claim_stdout()
    expected = os.environ.get(ENV_EXPECTED_DESKTOP, "")
    run_dir = os.environ.get(ENV_RUN_DIR, "")

    try:
        actual = desktops.current_desktop_name()
    except Exception as exc:
        ipc.write_message(
            channel, handshake(False, os.getpid(), "", expected, f"{type(exc).__name__}: {exc}")
        )
        return 1

    matched = bool(expected) and actual == expected
    ipc.write_message(
        channel,
        handshake(
            matched,
            os.getpid(),
            actual,
            expected,
            "" if matched else f"worker is on {actual!r}, expected {expected!r}",
        ),
    )
    if not matched:
        return 1

    try:
        ops_windows.set_job(process.create_kill_on_close_job())
    except Exception as exc:
        print(f"job object unavailable, launched apps will not auto-clean: {exc}")

    print(f"worker pid={os.getpid()} desktop={actual} session={os.environ.get(ENV_SESSION_ID)}")
    if actual != desktops.DEFAULT_DESKTOP:  # the user's live desktop is never a screen in the Chopper app
        _watch_close(actual)
        try:
            discovery.never_focus()
        except Exception as exc:
            print(f"UIA keeps its focus wait, actions are slower: {exc}")
    else:
        live_guard.start()
    handover = os.environ.get(ENV_HANDOVER) == "1"

    while True:
        try:
            message = ipc.read_message(sys.stdin.buffer)
        except ChopperError as exc:
            ipc.write_message(channel, response("", "", err(exc.code, exc.message, exc.details)))
            continue
        if message is None:
            if handover:  # the controller's process exited: the screen stays for the user
                channel.close()
                _stay_until_closed()
            break

        req_id = str(message.get("id", ""))
        op = str(message.get("op", ""))
        params = message.get("params") or {}

        if op == Op.SHUTDOWN:
            cleanup = ops_windows.close_owned_windows()
            ipc.write_message(
                channel,
                response(req_id, op, stamp(_ok_shutdown(cleanup), run_id=run_dir or None)),
            )
            break

        if op == Op.DETACH:
            from ....core.result import ok as _ok

            ipc.write_message(channel, response(req_id, op, _ok({"handed_over": True, "desktop": actual})))
            channel.close()  # EOF for the controller's reader thread, which would otherwise block its close()
            _stay_until_closed()
            break

        if op == Op.PING:
            from ....core.result import ok as _ok

            ipc.write_message(
                channel,
                response(req_id, op, _ok({"desktop": actual, "pid": os.getpid(),
                                          "live": live_guard.status() if live_guard.active() else None})),
            )
            continue

        if op in (Op.LIVE_RESUME, Op.LIVE_STOP):
            from ....core.result import ok as _ok

            (live_guard.resume if op == Op.LIVE_RESUME else live_guard.stop)()
            ipc.write_message(channel, response(req_id, op, _ok(live_guard.status())))
            continue

        handler = HANDLERS.get(op)
        if handler is None:
            ipc.write_message(
                channel,
                response(req_id, op, err(Code.PROTOCOL, f"unknown op: {op!r}")),
            )
            continue

        if op in RUN_DIR_OPS and run_dir:
            params.setdefault("run_dir", run_dir)

        refused = live_guard.blocked(op) if live_guard.active() and op not in READ_OPS else None
        if refused:
            ipc.write_message(channel, response(req_id, op, refused))
            continue

        with Timer() as timer:
            try:
                live_guard.acting(True)
                result = handler(params)
            except ChopperError as exc:
                result = err(exc.code, exc.message, exc.details)
            except Exception as exc:
                print(traceback.format_exc())
                result = err_from(exc)
            finally:
                live_guard.acting(False)
        ipc.write_message(
            channel, response(req_id, op, stamp(result, duration_ms=timer.ms, step_id=req_id))
        )

    return 0


def _watch_close(desktop: str) -> None:
    """The Chopper app's x for this screen sets the event: close what this worker launched and exit, at any time."""
    event = win32event.CreateEvent(None, True, False, close_event_name(desktop))

    def wait():
        win32event.WaitForSingleObject(event, win32event.INFINITE)
        ops_windows.close_owned_windows()
        os._exit(0)
    threading.Thread(target=wait, daemon=True, name="chopper-close-watch").start()


def _stay_until_closed() -> None:
    """Handed over: keep the desktop and its apps alive until the user closes the screen (the watch thread exits the
    process) or every window on it is gone for a while."""
    from ....core.settings import screens_settings

    empty_since = None
    while True:
        alive = [w for w in ops_windows._enumerate() if w["visible"] and w["title"]]
        empty_since = None if alive else (empty_since or time.monotonic())
        if empty_since and time.monotonic() - empty_since > screens_settings().empty_exit_s:
            ops_windows.close_owned_windows()
            return
        time.sleep(1.0)


def _ok_shutdown(cleanup: dict) -> dict:
    from ....core.result import ok as _ok

    windows = cleanup.get("windows", [])
    return _ok({"cleanup": windows, "closed": len(windows), "terminated": cleanup.get("terminated", [])})


if __name__ == "__main__":
    sys.exit(main())
