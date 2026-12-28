"""Desktop MCP tools.

Every description states its evidence boundary. click/type_keys are physical
input (SendInput) and only work in an approved isolated=false session on the
Default desktop; the other text and toggle tools are window-message or
UIA-pattern based and readback-verified.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any

from ..core import apps, guard, usertasks
from ..core.errors import ChopperError, Code
from ..core.redaction import get_redactor
from ..core.redaction.boundary import redact_result
from ..core.result import err, ok, stamp
from ..core.settings import screens_settings
from ..surfaces.desktop import session as sessions
from ..surfaces.desktop.protocol import Op
from ..surfaces.desktop.winapi import escape
from ..surfaces.terminal import policy, runner

DEFAULT_CALL_TIMEOUT = 120.0

from . import guarded


def _call(session_id: str, op: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
    try:
        session = sessions.get(session_id)
        result = session.client.call(op, params, timeout=timeout)
        if (result.get("error") or {}).get("code") == Code.PAUSED and not session.isolated:
            return _paused(session, op, params, timeout, result)
        return redact_result(stamp(result, run_id=session.run_id))
    except ChopperError as exc:
        return redact_result(err(exc.code, exc.message, exc.details))
    except Exception as exc:
        return redact_result(err(Code.INTERNAL, f"{type(exc).__name__}: {exc}"))


def _paused(session, op: str, params: dict[str, Any], timeout: float, out: dict[str, Any]) -> dict[str, Any]:
    """The user touched their live screen while Chopper worked: ask them once per pause whether to continue. They answer
    with the keys on the banner or in the Chopper app."""
    with _PAUSE_LOCK:
        asked = usertasks.get(_PAUSES.get(session.session_id, ""))
        if asked and asked.state not in usertasks.FINAL:
            return err(Code.APPROVAL, f"still paused; {op} was not done and is not queued. The user was asked already: "
                       "wait_for_user_tasks, then call this again", {"task_id": asked.id})
        result = _ask_to_continue(session, op, params, timeout, out)
        _PAUSES[session.session_id] = result["error"]["details"]["task_id"]
        threading.Thread(target=_watch_pause, args=(session, _PAUSES[session.session_id]), daemon=True).start()
        return result


_PAUSES: dict[str, str] = {}  # session id -> the question of its current pause
_PAUSE_LOCK = threading.Lock()


def _watch_pause(session, task_id: str) -> None:
    """The user's answer on the banner (keys, Esc twice) answers the question in the app too."""
    while (t := usertasks.get(task_id)) and t.state == "pending":
        try:
            mode = session.client.call("ping", {}, timeout=10.0)["data"]["live"]["mode"]
        except Exception:  # the session is gone, nothing left to answer
            return usertasks.cancel(task_id)
        if mode != "paused":
            return usertasks.decide(task_id, "approve" if mode == "running" else "reject")
        time.sleep(screens_settings().live_pause_look_s)


def _ask_to_continue(session, op: str, params: dict[str, Any], timeout: float, out: dict[str, Any]) -> dict[str, Any]:
    touched = ((out.get("error") or {}).get("details") or {}).get("touched") or "mouse or keyboard"
    reason = f"you used your {touched} while Chopper was working on your screen. Continue?"
    ask = err(Code.APPROVAL, reason, {"reason": reason, "screen": f"agent:{os.getpid()}", "detail": {
        "next action": op, "On your keyboard": "Ctrl+Shift+Space continues, Esc twice stops", "Approve": "Chopper continues on your screen and does it",
        "Reject": "Chopper stops and will not act on your screen again"}}, resolved_by="live_screen_pause")

    def resume(task) -> dict[str, Any]:
        _PAUSES.pop(session.session_id, None)  # another touch from here on is a new pause
        session.client.call(Op.LIVE_RESUME, {}, timeout=15.0)
        return _call(session.session_id, op, params, timeout)

    def stop(task) -> dict[str, Any]:
        session.client.call(Op.LIVE_STOP, {}, timeout=15.0)
        return {"ok": True}
    return redact_result(guarded.ask(op, {"session_id": session.session_id, **params}, ask, lambda: {},
                                     extra={"approve": resume, "reject": stop}))


def _guarded(tool: str, action: str, args: dict[str, Any], run) -> dict[str, Any]:
    """Pressing a submit-like button waits for the user's approval (core/guard.py); otherwise run the action."""
    reason = guard.desktop_reason(action, args["session_id"], args["hwnd"], args.get("query"))
    if not reason:
        return run()
    try:
        desktop = sessions.get(args["session_id"]).desktop_name
    except ChopperError as exc:
        return redact_result(err(exc.code, exc.message, exc.details))
    ask = err(Code.APPROVAL, reason, {"reason": reason, "screen": f"desktop:{desktop}",
                                      "detail": {"action": action, "app window": args["hwnd"]}})
    return redact_result(guarded.ask(tool, args, ask, run, fingerprint=lambda: _fields_hash(args["session_id"], args["hwnd"])))


def _fields_hash(session_id: str, hwnd: int) -> str | None:
    """The app window's field values and states (B22); straight from the worker, never redacted or returned."""
    try:
        out = sessions.get(session_id).client.call(Op.STATE_HASH, {"hwnd": hwnd, "fields": True}, timeout=60.0)
    except Exception:
        return None
    return out["data"]["hash"] if out.get("ok") else None


def register(server) -> None:
    @server.tool(
        name="start_session",
        description=(
            "Open a Chopper desktop session and return its session_id. Every other "
            "desktop tool needs it.\n"
            "isolated=true (default) creates a Win32 named desktop and runs the worker "
            "there, so windows stay off the user's screen. A named desktop is an "
            "isolation convenience, NOT a security boundary.\n"
            "isolated=false is a fallback that runs on the user's active Default "
            "desktop: windows become visible and interactive to the user, there is NO "
            "isolation, and the physical click/type_keys tools become available. It is "
            "not opened when you ask: the result is ok=false, code APPROVAL, with a task_id, and "
            "only the user's Approve in the Chopper app opens it (wait_for_user_tasks returns the "
            "session). Use it only after an isolated session has genuinely failed to run the "
            "target app, and put why in reason (shown on the user's approve card).\n"
            "On the live screen a banner tells the user Chopper is working; their own mouse or keyboard pauses "
            "it (the next acting call returns an APPROVAL task asking them to continue; read-only calls still "
            "work) and Esc twice stops it for good (calls return SESSION stopped: end_session)."
        ),
    )
    def start_session(isolated: bool = True, reason: str | None = None) -> dict[str, Any]:
        def start() -> dict[str, Any]:
            try:
                session = sessions.start_session(isolated=isolated)
                return ok(session.describe(), run_id=session.run_id)
            except ChopperError as exc:
                return err(exc.code, exc.message, exc.details)
        if isolated:
            return start()
        reason = "a desktop session on your live screen (no isolation)" + (f": {reason}" if reason else "")
        ask = err(Code.APPROVAL, reason, {
            "reason": reason, "screen": f"agent:{os.getpid()}",
            "detail": {"target": "Default desktop (your live screen)",
                       "impact": "the agent's windows appear on your screen; click/type_keys move the real mouse "
                                 "and send real keystrokes",
                       "your controls": "a banner shows while Chopper works; touching your mouse or keyboard pauses "
                                        "it; Esc twice stops it"}}, resolved_by="default_desktop_gate")
        return guarded.ask("start_session", {"isolated": False}, ask, start)

    @server.tool(
        name="end_session",
        description=(
            "Close a desktop session: shut the worker down, close only the windows this "
            "session launched (WM_CLOSE, never process termination), and release the "
            "desktop handle. Each cleanup step is reported independently."
        ),
    )
    def end_session(session_id: str) -> dict[str, Any]:
        try:
            return ok(sessions.end_session(session_id))
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)

    @server.tool(
        name="list_sessions",
        description="List the desktop sessions this server currently holds open.",
    )
    def list_sessions() -> dict[str, Any]:
        return ok({"sessions": sessions.list_sessions()})

    @server.tool(
        name="launch_app",
        description=(
            "Launch an executable on the session's desktop via CreateProcess with "
            "STARTUPINFO.lpDesktop, then poll for a new visible window.\n"
            "argv is a list, e.g. [\"notepad.exe\"]. Returns the launcher PID, the "
            "discovered window (hwnd/pid/title/class) and evidence_level.\n"
            "evidence_level is 'verified' only for notepad.exe; everything else is "
            "'unproven' - it may work, but no recorded evidence covers it. Packaged "
            "(UWP/Store) apps such as Calculator launch but never produce a window on a "
            "named desktop. The launcher PID is often NOT the PID that owns the window.\n"
            "The same command policy as run_command applies: installers, elevation and "
            "system tools become an approve task for the user (ok=false, code APPROVAL, "
            "task_id) and launch only on the user's Approve. Installers that need "
            "administrator rights cannot run on a named desktop at all."
        ),
    )
    def launch_app(
        session_id: str,
        argv: list[str],
        cwd: str | None = None,
        discovery_timeout: float = 30.0,
    ) -> dict[str, Any]:
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            return err(Code.POLICY, "argv must be a non-empty list of strings")
        try:
            argv = get_redactor().resolve_argv(argv)  # results show {{USERNAME_n}} paths; resolve them back
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)
        def launch() -> dict[str, Any]:
            before, started = (escape.snapshot() if isolated else set()), time.time()
            out = _call(session_id, Op.LAUNCH_APP, {"argv": argv, "cwd": cwd, "discovery_timeout": discovery_timeout,
                                                    "handoff_grace_s": screens_settings().handoff_grace_s},
                        timeout=discovery_timeout + 30.0)
            data = out.get("data") or ((out.get("error") or {}).get("details") or {})
            if not (isolated and (data.get("handed_off") or "exit_code" in data) and not data.get("window")):
                return out
            found = escape.wait_escaped(before, started, data["launcher_pid"], 1.0)
            if not found:
                return out
            apps.remember(argv[0], found)
            return redact_result(err(
                Code.WINDOW, f"{argv[0]} opened on the user's live screen, not on this hidden desktop: Windows itself "
                "starts it (a Store/packaged app), so a hidden desktop cannot host it. Chopper closed that window. It needs "
                "the user's live screen: start_session(isolated=false), which the user approves",
                {"argv": argv, "live_screen_needed": True,
                 "escaped": [{k: w[k] for k in ("title", "class", "process")} for w in found]},
                resolved_by="live_desktop_watch"))
        known = apps.live_only(argv[0])
        try:
            isolated = sessions.get(session_id).isolated
        except ChopperError as exc:
            return redact_result(err(exc.code, exc.message, exc.details))
        if known and isolated:  # seen before: refuse at once instead of opening it on the user's screen again
            return redact_result(err(Code.WINDOW, f"{known['app']} opens on the user's live screen, not on a hidden "
                                     "desktop (seen " + known["seen"] + "): Windows itself starts it (a Store/packaged "
                                     "app). It needs the user's live screen: start_session(isolated=false), which the user "
                                     "approves", {"argv": argv, "live_screen_needed": True, **known},
                                     resolved_by="app_launch_memory"))
        verdict = policy.classify(argv)
        if not verdict["requires_approval"]:
            return launch()
        try:
            screen = f"desktop:{sessions.get(session_id).desktop_name}"
        except ChopperError as exc:
            return redact_result(err(exc.code, exc.message, exc.details))
        safe = get_redactor().redact_argv(argv)
        ask = err(Code.APPROVAL, runner.approval_reason("launching this app", verdict),
                  runner.approval_details("launching this app", safe, verdict, screen), resolved_by="command_policy")
        args = {"session_id": session_id, "argv": argv, "cwd": cwd, "discovery_timeout": discovery_timeout}
        return redact_result(guarded.ask("launch_app", args, ask, launch))

    @server.tool(
        name="list_windows",
        description=(
            "List top-level windows on the session's desktop with hwnd, pid, title, "
            "class and visibility. hwnd is the identity to use for every other tool; a "
            "title alone is not a durable identifier."
        ),
    )
    def list_windows(
        session_id: str, only_visible: bool = True, title_contains: str | None = None
    ) -> dict[str, Any]:
        return _call(
            session_id,
            Op.LIST_WINDOWS,
            {"only_visible": only_visible, "title_contains": title_contains},
            timeout=60.0,
        )

    @server.tool(
        name="select_item",
        description=(
            "Select a list or tree item through the UIA SelectionItemPattern (e.g. a navigation-pane "
            "entry), then verify a mandatory postcondition. Not a mouse click. Use for elements whose "
            "actions include 'select'. expect accepts {\"title_contains\": ...} or the same forms as "
            "invoke. evidence_level is always 'unproven'."
        ),
    )
    def select_item(
        session_id: str, hwnd: int, query: dict[str, Any], expect: dict[str, Any], settle_s: float = 0.8
    ) -> dict[str, Any]:
        return _call(session_id, Op.SELECT_ITEM,
                     {"hwnd": hwnd, "query": query, "expect": expect, "settle_s": settle_s}, timeout=60.0)

    @server.tool(
        name="screenshot",
        description=(
            "Capture one window by hwnd using Win32 PrintWindow and save a PNG in the "
            "session's artifact directory. Returns path, dimensions and a blank verdict.\n"
            "Proven for Notepad. GPU-rendered, Electron and Chromium windows may return "
            "a blank frame; when the frame is a single flat colour the call reports "
            "ok=false rather than a false success."
        ),
    )
    def screenshot(session_id: str, hwnd: int, name: str | None = None) -> dict[str, Any]:
        return _call(session_id, Op.SCREENSHOT, {"hwnd": hwnd, "name": name}, timeout=120.0)

    @server.tool(
        name="set_value",
        description=(
            "Set an element's text through the UIA ValuePattern and verify it by reading "
            "the value back. Fails if the pattern is missing, read-only, or the readback "
            "does not match.\n"
            "This is NOT typing. It does not generate keystrokes, fire key events, or "
            "work on controls without a writable ValuePattern.\n"
            "query selects the element: prefer {\"ref\": ...} from find_elements; otherwise "
            "{\"automation_id\": ...} or {\"name\": ..., \"control_type\": ...}. Resolution order "
            "is ref, automation_id, exact name, then fuzzy name; the match used is reported in "
            "resolved_by."
        ),
    )
    def set_value(
        session_id: str, hwnd: int, query: dict[str, Any], value: str
    ) -> dict[str, Any]:
        try:
            value = get_redactor().resolve(value)  # inbound: {{TYPE_n}} -> real value, in-process only
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)
        return _call(
            session_id,
            Op.SET_VALUE,
            {"hwnd": hwnd, "query": query, "value": value},
            timeout=120.0,
        )

    @server.tool(
        name="invoke",
        description=(
            "Invoke an element through the UIA InvokePattern and then verify a required "
            "postcondition. This is NOT a mouse click and no cursor moves.\n"
            "expect is mandatory because a successful Invoke() call is not proof the UI "
            "changed. Use {\"query\": {...}, \"name_equals\": \"...\"} or "
            "{\"query\": {...}, \"value_equals\": \"...\"} or "
            "{\"query\": {...}, \"toggle_state_equals\": 0|1|2} or "
            "{\"query\": {...}, \"exists\": true}.\n"
            "msaa_fallback=true (default false): only when the element has no "
            "InvokePattern, call MSAA accDoDefaultAction on the element's own HWND "
            "instead (evidence_level 'unproven'). Many elements accept it as a silent "
            "no-op, so pick an expect that proves the change. resolved_by ends with "
            "'+uia_invoke_pattern' or '+msaa_default_action'.\n"
            "Recorded evidence covers an own-process native Win32 button only; invoking "
            "third-party application controls is unproven."
        ),
    )
    def invoke(
        session_id: str,
        hwnd: int,
        query: dict[str, Any],
        expect: dict[str, Any],
        settle_s: float = 0.5,
        msaa_fallback: bool = False,
    ) -> dict[str, Any]:
        args = {"session_id": session_id, "hwnd": hwnd, "query": query, "expect": expect, "settle_s": settle_s,
                "msaa_fallback": msaa_fallback}
        return _guarded("invoke", "invoke", args, lambda: _call(
            session_id, Op.INVOKE,
            {"hwnd": hwnd, "query": query, "expect": expect, "settle_s": settle_s, "msaa_fallback": msaa_fallback},
            timeout=120.0))

    @server.tool(
        name="post_text",
        description=(
            "Message-based text injection: PostMessage WM_CHAR, one per UTF-16 code unit "
            "(non-BMP characters as surrogate pairs), into the resolved element's own "
            "native HWND, then verify by reading the control text back (UIA Value/Text "
            "pattern or WM_GETTEXT); ok=false if the readback does not contain the text.\n"
            "This is NOT physical typing: no key-down/up events, no shortcuts, no "
            "modifiers. Printable text only: newline, tab and other control characters "
            "are rejected (modern Notepad ignores WM_CHAR newlines; use set_value for "
            "multi-line text). The control must honor posted WM_CHAR. The "
            "element must have its own HWND (not the top-level window) and be an Edit or "
            "Document.\n"
            "Proven on modern Notepad's 'Text editor': evidence_level is 'verified' only "
            "for a RichEditD2DPT control in notepad.exe; every other target is "
            "'unproven'. The result never echoes the text."
        ),
    )
    def post_text(
        session_id: str,
        hwnd: int,
        query: dict[str, Any],
        text: str,
        readback_timeout: float = 3.0,
    ) -> dict[str, Any]:
        try:
            text = get_redactor().resolve(text)
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)
        return _call(
            session_id,
            Op.POST_TEXT,
            {"hwnd": hwnd, "query": query, "text": text, "readback_timeout": readback_timeout},
            timeout=readback_timeout + 60.0,
        )

    @server.tool(
        name="post_stroke",
        description=(
            "Draw one stroke on a canvas-like element by posting mouse messages to its own native HWND: "
            "WM_LBUTTONDOWN at the first point, WM_MOUSEMOVE (button held) through the rest, WM_LBUTTONUP "
            "at the last. points are [x, y] client coordinates of the element (at least 2). Verified by a "
            "PrintWindow pixel diff of the element: ok=false if nothing changed. data.size is the element's [width, height] (points outside it are refused with the size). Not physical input, and "
            "many apps ignore posted mouse messages (modern Paint does). Evidence is 'verified' only for "
            "Chopper's test app canvas (python -m chopper.testapp, class ChopperCanvas)."
        ),
    )
    def post_stroke(session_id: str, hwnd: int, query: dict[str, Any], points: list[list[int]],
                    readback_timeout: float = 3.0) -> dict[str, Any]:
        return _call(session_id, Op.POST_STROKE, {"hwnd": hwnd, "query": query, "points": points,
                                                   "readback_timeout": readback_timeout},
                     timeout=readback_timeout + 60.0)

    @server.tool(
        name="set_control_text",
        description=(
            "SendMessage WM_SETTEXT to the resolved element's own HWND, replacing its "
            "whole text, then verify with an exact WM_GETTEXT readback. For classic "
            "Win32 Edit/RichEdit controls (Edit/Document control_type with their own "
            "HWND).\n"
            "Does not fire typing or key events; the app may re-validate or override the "
            "text, in which case ok=false. Distinct from set_value, which uses the UIA "
            "ValuePattern. Proven on charmap's 'Characters to copy': evidence_level is "
            "'verified' only for a RICHEDIT50W control in charmap.exe; every other target "
            "is 'unproven'. The result never echoes the text."
        ),
    )
    def set_control_text(
        session_id: str,
        hwnd: int,
        query: dict[str, Any],
        text: str,
        readback_timeout: float = 3.0,
    ) -> dict[str, Any]:
        try:
            text = get_redactor().resolve(text)
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)
        return _call(
            session_id,
            Op.SET_CONTROL_TEXT,
            {"hwnd": hwnd, "query": query, "text": text, "readback_timeout": readback_timeout},
            timeout=readback_timeout + 60.0,
        )

    @server.tool(
        name="toggle_control",
        description=(
            "Toggle a checkbox-like element through the UIA TogglePattern and verify the "
            "ToggleState readback (0 Off, 1 On, 2 Indeterminate). Without expect_state "
            "it toggles once and requires a change; with expect_state it toggles at most "
            "twice to reach it and fails if unreachable. Returns before/after states.\n"
            "This is NOT a mouse click. Proven on charmap's 'Advanced view' checkbox: "
            "evidence_level is 'verified' only for a Button control in charmap.exe; "
            "every other target is 'unproven'."
        ),
    )
    def toggle_control(
        session_id: str,
        hwnd: int,
        query: dict[str, Any],
        expect_state: int | None = None,
        readback_timeout: float = 3.0,
    ) -> dict[str, Any]:
        args = {"session_id": session_id, "hwnd": hwnd, "query": query, "expect_state": expect_state,
                "readback_timeout": readback_timeout}
        return _guarded("toggle_control", "toggle", args, lambda: _call(
            session_id, Op.TOGGLE_CONTROL,
            {"hwnd": hwnd, "query": query, "expect_state": expect_state, "readback_timeout": readback_timeout},
            timeout=readback_timeout + 60.0))

    @server.tool(
        name="click",
        description=(
            "PHYSICAL mouse click (SendInput: the real cursor moves). Only works in an "
            "approved isolated=false session; on a named desktop it is refused with "
            "UNPROVEN. Pass exactly one of query (clicks the element's centre; prefer "
            "{\"ref\": ...}) or point {\"x\", \"y\"} in window pixels, the same space as "
            "screenshot. button: left|right|middle; double=true for a double click.\n"
            "Chopper brings the window to the foreground and refuses if it does not become "
            "foreground or another window covers the point. expect is mandatory, same forms "
            "as invoke plus {\"title_contains\": ...} and {\"query\": ..., \"value_contains\": ...}. "
            "The user moving the mouse at the same time can misdirect the click. "
            "evidence_level is 'unproven'."
        ),
    )
    def click(
        session_id: str,
        hwnd: int,
        expect: dict[str, Any],
        query: dict[str, Any] | None = None,
        point: dict[str, int] | None = None,
        button: str = "left",
        double: bool = False,
        settle_s: float = 0.5,
    ) -> dict[str, Any]:
        params = {"hwnd": hwnd, "expect": expect, "query": query, "point": point, "button": button,
                  "double": double, "settle_s": settle_s}
        return _guarded("click", "click", {"session_id": session_id, **params},
                        lambda: _call(session_id, Op.CLICK, params, timeout=60.0))

    @server.tool(
        name="type_keys",
        description=(
            "PHYSICAL keyboard input (SendInput real keystrokes) to the focused window. Only "
            "works in an approved isolated=false session; on a named desktop it is refused "
            "with UNPROVEN. Pass exactly one of text (literal text; newlines press Enter, tabs "
            "press Tab) or keys (pywinauto send_keys syntax for shortcuts, e.g. \"^a{DELETE}\", "
            "\"^s\", \"{ENTER}\"). Optional query focuses that element first (prefer {\"ref\": ...}).\n"
            "Chopper brings the window to the foreground and refuses if it does not become "
            "foreground. expect is mandatory, same forms as click; for typed text use "
            "{\"query\": ..., \"value_contains\": ...}. The result never echoes the text. The "
            "user typing at the same time can interleave keys. evidence_level is 'unproven'."
        ),
    )
    def type_keys(
        session_id: str,
        hwnd: int,
        expect: dict[str, Any],
        text: str | None = None,
        keys: str | None = None,
        query: dict[str, Any] | None = None,
        settle_s: float = 0.5,
    ) -> dict[str, Any]:
        try:
            redactor = get_redactor()
            text = redactor.resolve(text) if text is not None else None
            if "value_contains" in expect:
                expect = {**expect, "value_contains": redactor.resolve(str(expect["value_contains"]))}
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)
        params = {"hwnd": hwnd, "expect": expect, "text": text, "keys": keys, "query": query,
                  "settle_s": settle_s}
        timeout = 60.0 + 0.05 * len(text or keys or "")
        return _call(session_id, Op.TYPE_KEYS, params, timeout=timeout)

    @server.tool(
        name="wait_for_element",
        description=(
            "Poll a window's UIA tree until an element matches the query or the timeout "
            "expires. On timeout the error lists the closest candidates actually present, "
            "so the next query can be corrected."
        ),
    )
    def wait_for_element(
        session_id: str, hwnd: int, query: dict[str, Any], timeout: float = 15.0
    ) -> dict[str, Any]:
        return _call(
            session_id,
            Op.WAIT_FOR_ELEMENT,
            {"hwnd": hwnd, "query": query, "timeout": timeout},
            timeout=timeout + 60.0,
        )

    @server.tool(
        name="close_window",
        description=(
            "Ask a window to close with WM_CLOSE and confirm it is gone. Never terminates "
            "a process: modern Notepad delegates windows to other processes, so killing a "
            "PID could take unrelated windows with it. A window with unsaved work asks first: the error names the "
            "question's window (question_hwnd); find its button (Save, Don't Save) and invoke it."
        ),
    )
    def close_window(session_id: str, hwnd: int, timeout: float = 5.0) -> dict[str, Any]:
        return _call(
            session_id, Op.CLOSE_WINDOW, {"hwnd": hwnd, "timeout": timeout}, timeout=60.0
        )
