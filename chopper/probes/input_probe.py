"""Input-injection research probe for an INACTIVE Win32 named desktop.

Determines which click/keystroke methods actually work against apps running on
a CreateDesktop() named desktop. Every method is judged by reading the target's
state back (UIA / window text / control state), never by an API return value.

Two roles in one file:
  parent  (default) -- runs on the Default desktop. Creates a fresh named
          desktop per iteration, launches THIS script as a child on it with
          CreateProcess+lpDesktop, waits, then force-cleans the apps the child
          launched and closes the desktop. Never calls SwitchDesktop.
  --child -- launched ON the named desktop. Verifies its own desktop, launches
          notepad.exe + charmap.exe there, runs every method with readback, and
          writes results JSON + PrintWindow screenshots.

Rerun:  <venv>\\Scripts\\python.exe probes\\input_probe.py   (cwd = chopper/)
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import random
import string
import sys
import time
from pathlib import Path

import win32api
import win32con
import win32event
import win32gui
import win32process

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.surfaces.desktop.winapi import capture, desktops, process

ITERATIONS = 2
CHILD_TIMEOUT_MS = 120_000
NOTEPAD = r"C:\Windows\System32\notepad.exe"
CHARMAP = r"C:\Windows\System32\charmap.exe"

ENV_RUN_DIR = "PROBE_RUN_DIR"
ENV_DESKTOP = "PROBE_DESKTOP"
ENV_ITER = "PROBE_ITER"

# ---- Win32 messaging primitives (explicit argtypes; pointers must not truncate on x64) ----
_user32 = ctypes.WinDLL("user32", use_last_error=True)

WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_SETTEXT = 0x000C
WM_CHAR = 0x0102
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
EM_REPLACESEL = 0x00C2
BM_CLICK = 0x00F5
MK_LBUTTON = 0x0001

_SendNum = _user32.SendMessageW
_SendNum.argtypes = [wt.HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
_SendNum.restype = ctypes.c_ssize_t

_SendTextIn = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wt.HWND, ctypes.c_uint, ctypes.c_size_t, wt.LPCWSTR
)(("SendMessageW", _user32))

_SendTextOut = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wt.HWND, ctypes.c_uint, ctypes.c_size_t, wt.LPWSTR
)(("SendMessageW", _user32))

_PostNum = _user32.PostMessageW
_PostNum.argtypes = [wt.HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
_PostNum.restype = wt.BOOL


def _lparam_xy(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def get_text(hwnd: int) -> str:
    length = _SendNum(hwnd, WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(length + 1)
    _SendTextOut(hwnd, WM_GETTEXT, length + 1, buf)
    return buf.value


def set_text(hwnd: int, text: str) -> int:
    return _SendTextIn(hwnd, WM_SETTEXT, 0, text)


# ---- SendInput (expected to fail on an inactive desktop; we record whatever happens) ----
INPUT_KEYBOARD = 1
INPUT_MOUSE = 0
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _U)]


def _send_inputs(inputs: list[_INPUT]) -> tuple[int, int]:
    arr = (_INPUT * len(inputs))(*inputs)
    ctypes.set_last_error(0)
    sent = _user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    return int(sent), ctypes.get_last_error()


def sendinput_unicode(text: str) -> tuple[int, int]:
    inputs = []
    for ch in text:
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            e = _INPUT(type=INPUT_KEYBOARD)
            e.ki = _KEYBDINPUT(0, ord(ch), flags, 0, None)
            inputs.append(e)
    return _send_inputs(inputs)


def sendinput_lclick() -> tuple[int, int]:
    inputs = []
    for flags in (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP):
        e = _INPUT(type=INPUT_MOUSE)
        e.mi = _MOUSEINPUT(0, 0, 0, flags, 0, None)
        inputs.append(e)
    return _send_inputs(inputs)


def rand_marker(tag: str) -> str:
    return f"{tag}{''.join(random.choices(string.digits, k=5))}"


# ============================ CHILD (runs ON the named desktop) ============================

def _find_child_hwnd(top: int, class_substr: str) -> int | None:
    hit: list[int] = []

    def cb(hwnd, _):
        try:
            if class_substr.lower() in win32gui.GetClassName(hwnd).lower():
                hit.append(hwnd)
                return False
        except Exception:
            pass
        return True

    def recurse(parent):
        kids: list[int] = []
        win32gui.EnumChildWindows(parent, lambda h, _: (kids.append(h), True)[1], None)
        for k in kids:
            try:
                if class_substr.lower() in win32gui.GetClassName(k).lower():
                    hit.append(k)
                    return True
            except Exception:
                pass
        for k in kids:
            if recurse(k):
                return True
        return False

    try:
        recurse(top)
    except Exception:
        pass
    return hit[0] if hit else None


def _enum_charmap_controls(top: int) -> dict:
    out = {"edit": None, "select": None, "advanced": None}
    kids: list[int] = []
    try:
        win32gui.EnumChildWindows(top, lambda h, _: (kids.append(h), True)[1], None)
    except Exception:
        pass
    for h in kids:
        try:
            cls = win32gui.GetClassName(h)
            txt = win32gui.GetWindowText(h)
            cid = win32gui.GetDlgCtrlID(h)
        except Exception:
            continue
        if cls.lower().startswith("edit") and out["edit"] is None:
            out["edit"] = h
        if cls == "Button" and (txt.replace("&", "") == "Select" or cid == 103):
            out["select"] = h
        if cls == "Button" and "advanced" in txt.replace("&", "").lower():
            out["advanced"] = h
    return out


def _discover_window(before: set[int], title_substr: str, timeout: float = 25.0) -> dict | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        found: list[dict] = []

        def cb(hwnd, _):
            try:
                if hwnd in before or not win32gui.IsWindowVisible(hwnd):
                    return True
                title = win32gui.GetWindowText(hwnd)
                if title_substr.lower() in title.lower():
                    _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                    found.append({"hwnd": hwnd, "pid": int(pid), "title": title,
                                  "class": win32gui.GetClassName(hwnd)})
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(cb, None)
        except win32gui.error as exc:
            if exc.winerror != 6:
                raise
        if found:
            return found[0]
        time.sleep(0.5)
    return None


def _enum_all() -> set[int]:
    acc: set[int] = set()
    try:
        win32gui.EnumWindows(lambda h, _: (acc.add(h), True)[1], None)
    except win32gui.error as exc:
        if exc.winerror != 6:
            raise
    return acc


def _read_notepad(top: int) -> tuple[str, int | None]:
    """Return (document_text, editor_hwnd) via UIA; HWND via class fallback."""
    from pywinauto import Application

    text = ""
    editor_hwnd = _find_child_hwnd(top, "RichEdit")
    try:
        app = Application(backend="uia").connect(handle=top, timeout=10)
        win = app.window(handle=top)
        editor = None
        for ctrl in win.descendants():
            if ctrl.element_info.name == "Text editor":
                editor = ctrl
                break
        if editor is not None:
            if editor_hwnd is None and editor.element_info.handle:
                editor_hwnd = int(editor.element_info.handle)
            try:
                text = editor.iface_value.CurrentValue
            except Exception:
                try:
                    text = editor.iface_text.DocumentRange.GetText(1_000_000)
                except Exception:
                    text = ""
    except Exception:
        pass
    return text or "", editor_hwnd


def _verdict(passed: bool, **extra) -> dict:
    return {"verdict": "PASS" if passed else "FAIL", **extra}


def _run_notepad_methods(top: int, editor_hwnd: int | None, settle: float = 0.6) -> dict:
    from pywinauto import Application

    results: dict[str, dict] = {}

    def contains(marker: str) -> bool:
        time.sleep(settle)
        text, _ = _read_notepad(top)
        return marker in text

    # K1 SendInput unicode after SetForegroundWindow
    m = rand_marker("K1")
    try:
        try:
            fg = bool(win32gui.SetForegroundWindow(top))
        except Exception as fexc:
            fg = f"{type(fexc).__name__}: {fexc}"
        sent, gle = sendinput_unicode(m)
        results["K1_sendinput_unicode"] = _verdict(
            contains(m), setforeground=fg, sendinput_count=sent, last_error=gle, marker=m)
    except Exception as exc:
        results["K1_sendinput_unicode"] = _verdict(False, error=f"{type(exc).__name__}: {exc}")

    # K2 pywinauto type_keys
    m = rand_marker("K2")
    try:
        app = Application(backend="uia").connect(handle=top, timeout=10)
        win = app.window(handle=top)
        editor = next((c for c in win.descendants()
                       if c.element_info.name == "Text editor"), win)
        try:
            win.set_focus()
        except Exception:
            pass
        editor.type_keys(m, with_spaces=True)
        results["K2_type_keys"] = _verdict(contains(m), marker=m)
    except Exception as exc:
        results["K2_type_keys"] = _verdict(False, error=f"{type(exc).__name__}: {exc}", marker=m)

    # K3 PostMessage WM_CHAR to edit HWND
    m = rand_marker("K3")
    if editor_hwnd:
        try:
            for ch in m:
                _PostNum(editor_hwnd, WM_CHAR, ord(ch), 0)
            results["K3_wm_char"] = _verdict(contains(m), editor_hwnd=editor_hwnd, marker=m)
        except Exception as exc:
            results["K3_wm_char"] = _verdict(False, error=f"{type(exc).__name__}: {exc}", marker=m)
    else:
        results["K3_wm_char"] = _verdict(False, error="no edit HWND found", marker=m)

    # K4 PostMessage WM_KEYDOWN/WM_KEYUP (VK) to edit HWND
    m = rand_marker("K4")  # digits only -> VK == ord
    if editor_hwnd:
        try:
            for ch in m:
                vk = ord(ch.upper())
                _PostNum(editor_hwnd, WM_KEYDOWN, vk, 0)
                _PostNum(editor_hwnd, WM_KEYUP, vk, 0)
            results["K4_wm_keydown_up"] = _verdict(contains(m), editor_hwnd=editor_hwnd, marker=m)
        except Exception as exc:
            results["K4_wm_keydown_up"] = _verdict(False, error=f"{type(exc).__name__}: {exc}", marker=m)
    else:
        results["K4_wm_keydown_up"] = _verdict(False, error="no edit HWND found", marker=m)

    # K5 pywinauto message-based send (send_chars / send_keystrokes) if present in this version
    m = rand_marker("K5")
    try:
        app = Application(backend="uia").connect(handle=top, timeout=10)
        win = app.window(handle=top)
        editor = next((c for c in win.descendants()
                       if c.element_info.name == "Text editor"), win)
        method = next((n for n in ("send_chars", "send_keystrokes") if hasattr(editor, n)), None)
        if method is None:
            results["K5_message_send"] = _verdict(
                False, error="send_chars/send_keystrokes not available in pywinauto 0.6.9", marker=m)
        else:
            getattr(editor, method)(m)
            results["K5_message_send"] = _verdict(contains(m), used=method, marker=m)
    except Exception as exc:
        results["K5_message_send"] = _verdict(False, error=f"{type(exc).__name__}: {exc}", marker=m)

    return results


def _charmap_click_test(top: int, controls: dict, do_click, label: str) -> dict:
    edit, button = controls["edit"], controls["select"]
    if not edit or not button:
        return _verdict(False, error=f"missing control (edit={edit}, select={button})")
    try:
        set_text(edit, "")
        time.sleep(0.2)
        do_click(button)
        time.sleep(0.6)
        after = get_text(edit)
        return _verdict(len(after) > 0, edit_hwnd=edit, button_hwnd=button,
                        edit_text_len=len(after), edit_text_repr=repr(after))
    except Exception as exc:
        return _verdict(False, error=f"{type(exc).__name__}: {exc}", label=label)


def _run_charmap_methods(top: int) -> dict:
    results: dict[str, dict] = {}
    controls = _enum_charmap_controls(top)
    results["_controls"] = dict(controls)
    edit = controls["edit"]

    # K6a SendMessage WM_SETTEXT on the classic Edit (non-keystroke baseline)
    if edit:
        try:
            marker = rand_marker("K6a")
            set_text(edit, marker)
            time.sleep(0.3)
            got = get_text(edit)
            results["K6a_wm_settext"] = _verdict(marker in got, edit_hwnd=edit,
                                                 readback=repr(got), marker=marker)
        except Exception as exc:
            results["K6a_wm_settext"] = _verdict(False, error=f"{type(exc).__name__}: {exc}")
        # K6b EM_REPLACESEL after clearing the selection
        try:
            set_text(edit, "")
            time.sleep(0.2)
            repl = rand_marker("K6b")
            _SendTextIn(edit, EM_REPLACESEL, 1, repl)
            time.sleep(0.3)
            got = get_text(edit)
            results["K6b_em_replacesel"] = _verdict(repl in got, edit_hwnd=edit,
                                                    readback=repr(got), marker=repl)
        except Exception as exc:
            results["K6b_em_replacesel"] = _verdict(False, error=f"{type(exc).__name__}: {exc}")
    else:
        results["K6a_wm_settext"] = _verdict(False, error="no charmap Edit HWND")
        results["K6b_em_replacesel"] = _verdict(False, error="no charmap Edit HWND")

    # M4b decisive message-click check: BM_CLICK the 'Advanced view' checkbox and read
    # its toggle state back (BM_GETCHECK). Independent of grid selection, so it answers
    # "does a message-based button click register at all" without charmap's copy semantics.
    adv = controls["advanced"]
    if adv:
        try:
            BM_GETCHECK = 0x00F0
            before = _SendNum(adv, BM_GETCHECK, 0, 0)
            _SendNum(adv, BM_CLICK, 0, 0)
            time.sleep(0.4)
            after = _SendNum(adv, BM_GETCHECK, 0, 0)
            _SendNum(adv, BM_CLICK, 0, 0)  # toggle back
            results["M4b_bm_click_checkbox"] = _verdict(
                after != before, checkbox_hwnd=adv, check_before=before, check_after=after)
        except Exception as exc:
            results["M4b_bm_click_checkbox"] = _verdict(False, error=f"{type(exc).__name__}: {exc}")
    else:
        results["M4b_bm_click_checkbox"] = _verdict(False, error="no 'Advanced view' checkbox HWND")

    # M3 PostMessage WM_LBUTTONDOWN/UP (client coords) to Select button
    def post_click(h):
        r = win32gui.GetClientRect(h)
        x, y = (r[2] - r[0]) // 2, (r[3] - r[1]) // 2
        _PostNum(h, WM_LBUTTONDOWN, MK_LBUTTON, _lparam_xy(x, y))
        _PostNum(h, WM_LBUTTONUP, 0, _lparam_xy(x, y))
    results["M3_postmessage_lbutton"] = _charmap_click_test(top, controls, post_click, "M3")

    # M4 SendMessage BM_CLICK to Select button
    def bm_click(h):
        _SendNum(h, BM_CLICK, 0, 0)
    results["M4_sendmessage_bm_click"] = _charmap_click_test(top, controls, bm_click, "M4")

    # M5 pywinauto message-based click() on the Select button
    def pwa_click(_h):
        from pywinauto import Application
        app = Application(backend="uia").connect(handle=top, timeout=10)
        win = app.window(handle=top)
        btn = win.child_window(auto_id="103", control_type="Button")
        try:
            btn.click()
        except Exception:
            btn.iface_invoke.Invoke()
    results["M5_pywinauto_click"] = _charmap_click_test(top, controls, pwa_click, "M5")

    return results


def _run_mouse_fail_methods(top: int) -> dict:
    """M1/M2 are expected to fail on an inactive desktop; record the exact error."""
    results: dict[str, dict] = {}

    # M1 SetCursorPos + SendInput click
    try:
        rect = win32gui.GetWindowRect(top)
        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        ctypes.set_last_error(0)
        ok = _user32.SetCursorPos(cx, cy)
        gle = ctypes.get_last_error()
        if not ok:
            results["M1_setcursorpos_sendinput"] = _verdict(
                False, setcursorpos_ok=False, last_error=gle,
                error=str(ctypes.WinError(gle)))
        else:
            sent, sgle = sendinput_lclick()
            results["M1_setcursorpos_sendinput"] = _verdict(
                False, setcursorpos_ok=True, sendinput_count=sent, last_error=sgle,
                note="API path ran but effect is not verifiable -> FAIL by honesty rule")
    except Exception as exc:
        results["M1_setcursorpos_sendinput"] = _verdict(False, error=f"{type(exc).__name__}: {exc}")

    # M2 pywinauto click_input
    try:
        from pywinauto import Application
        app = Application(backend="uia").connect(handle=top, timeout=10)
        win = app.window(handle=top)
        win.click_input()
        results["M2_click_input"] = _verdict(
            False, note="click_input returned without raising; effect not verifiable -> FAIL")
    except Exception as exc:
        results["M2_click_input"] = _verdict(False, error=f"{type(exc).__name__}: {exc}")

    return results


def run_child() -> int:
    run_dir = Path(os.environ[ENV_RUN_DIR])
    expected = os.environ.get(ENV_DESKTOP, "")
    iteration = os.environ.get(ENV_ITER, "0")
    out = {"iteration": iteration, "launched_pids": [], "window_pids": [], "desktop": None}

    try:
        actual = desktops.current_desktop_name()
    except Exception as exc:
        out["fatal"] = f"could not read own desktop: {exc}"
        (run_dir / f"child_iter{iteration}.json").write_text(json.dumps(out, indent=2, default=str))
        return 1
    out["desktop"] = actual
    if actual != expected or actual == desktops.DEFAULT_DESKTOP:
        out["fatal"] = f"refusing to run: on {actual!r}, expected {expected!r} (never Default)"
        (run_dir / f"child_iter{iteration}.json").write_text(json.dumps(out, indent=2, default=str))
        return 1

    # Launch targets on THIS desktop (children inherit the desktop; lpDesktop set anyway).
    before = _enum_all()
    for exe, substr, key in ((NOTEPAD, "Notepad", "notepad"), (CHARMAP, "Character Map", "charmap")):
        try:
            handle, pid = process.launch([exe], actual)
            win32api.CloseHandle(handle)
            out["launched_pids"].append({"exe": key, "launcher_pid": pid})
        except Exception as exc:
            out.setdefault("launch_errors", {})[key] = f"{type(exc).__name__}: {exc}"

    notepad_win = _discover_window(before, "Notepad")
    charmap_win = _discover_window(before, "Character Map")
    out["notepad_window"] = notepad_win
    out["charmap_window"] = charmap_win
    for w in (notepad_win, charmap_win):
        if w:
            out["window_pids"].append(w["pid"])

    methods: dict[str, dict] = {}
    try:
        if notepad_win:
            top = notepad_win["hwnd"]
            _text0, editor_hwnd = _read_notepad(top)
            out["notepad_editor_hwnd"] = editor_hwnd
            try:
                methods["notepad"] = _run_notepad_methods(top, editor_hwnd)
            except Exception as exc:
                methods["notepad"] = {"error": f"{type(exc).__name__}: {exc}"}
            try:
                methods["notepad_mouse"] = _run_mouse_fail_methods(top)
            except Exception as exc:
                methods["notepad_mouse"] = {"error": f"{type(exc).__name__}: {exc}"}
            try:
                out["notepad_screenshot"] = capture.capture_window(
                    top, run_dir / f"notepad_iter{iteration}.png")
            except Exception as exc:
                out["notepad_screenshot"] = {"error": f"{type(exc).__name__}: {exc}"}
        else:
            methods["notepad"] = {"error": "notepad window never appeared"}

        if charmap_win:
            top = charmap_win["hwnd"]
            try:
                methods["charmap"] = _run_charmap_methods(top)
            except Exception as exc:
                methods["charmap"] = {"error": f"{type(exc).__name__}: {exc}"}
            try:
                out["charmap_screenshot"] = capture.capture_window(
                    top, run_dir / f"charmap_iter{iteration}.png")
            except Exception as exc:
                out["charmap_screenshot"] = {"error": f"{type(exc).__name__}: {exc}"}
        else:
            methods["charmap"] = {"error": "charmap window never appeared"}
    finally:
        out["methods"] = methods
        # Best-effort WM_CLOSE on our windows (parent force-terminates survivors by PID).
        for w in (notepad_win, charmap_win):
            if w and win32gui.IsWindow(w["hwnd"]):
                try:
                    win32gui.PostMessage(w["hwnd"], win32con.WM_CLOSE, 0, 0)
                except Exception:
                    pass
        (run_dir / f"child_iter{iteration}.json").write_text(
            json.dumps(out, indent=2, default=str), encoding="utf-8")
    return 0


# ============================ PARENT (Default desktop) ============================

def _proc_snapshot() -> dict[str, set[int]]:
    import psutil
    snap: dict[str, set[int]] = {"notepad.exe": set(), "charmap.exe": set()}
    for p in psutil.process_iter(["name", "pid"]):
        name = (p.info.get("name") or "").lower()
        if name in snap:
            snap[name].add(p.info["pid"])
    return snap


def _terminate_pid(pid: int) -> bool:
    import psutil
    try:
        p = psutil.Process(pid)
        p.terminate()
        try:
            p.wait(timeout=5)
        except psutil.TimeoutExpired:
            p.kill()
        return True
    except psutil.NoSuchProcess:
        return True
    except Exception:
        return False


def run_parent() -> int:
    from chopper.core.paths import ARTIFACTS_DIR

    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_dir = ARTIFACTS_DIR / f"{stamp}_input_probe"
    run_dir.mkdir(parents=True, exist_ok=True)

    import psutil  # noqa: F401 (verify dependency up front)
    before_snap = _proc_snapshot()

    script = str(Path(__file__).resolve())
    report: dict = {"run_dir": str(run_dir), "iterations": [], "python": sys.executable}

    for i in range(1, ITERATIONS + 1):
        desktop_name = f"ChopperProbe_{stamp}_{i}"
        iter_rec: dict = {"iteration": i, "desktop": desktop_name}
        handle = desktops.create_desktop(desktop_name)
        env = dict(os.environ)
        env[ENV_RUN_DIR] = str(run_dir)
        env[ENV_DESKTOP] = desktop_name
        env[ENV_ITER] = str(i)
        env["PYTHONUTF8"] = "1"

        child_handle = None
        try:
            child_handle, child_pid = process.launch(
                [sys.executable, script, "--child"], desktop_name, env=env)
            iter_rec["child_pid"] = child_pid
            waited = win32event.WaitForSingleObject(child_handle, CHILD_TIMEOUT_MS)
            iter_rec["child_exit"] = "signaled" if waited == win32event.WAIT_OBJECT_0 else f"wait={waited}"
            if waited != win32event.WAIT_OBJECT_0:
                _terminate_pid(child_pid)
        finally:
            child_json = run_dir / f"child_iter{i}.json"
            if child_json.exists():
                iter_rec["result"] = json.loads(child_json.read_text(encoding="utf-8"))
            else:
                iter_rec["result"] = {"error": "child produced no JSON"}

            # Terminate app PIDs the child launched/owned, then release the desktop.
            killed = []
            res = iter_rec.get("result", {})
            pids = {w["pid"] for w in [res.get("notepad_window"), res.get("charmap_window")] if w}
            pids |= {lp["launcher_pid"] for lp in res.get("launched_pids", [])}
            time.sleep(1.0)
            for pid in pids:
                killed.append({"pid": pid, "terminated": _terminate_pid(pid)})
            iter_rec["cleanup_terminated"] = killed
            if child_handle:
                win32api.CloseHandle(child_handle)
            iter_rec["desktop_closed"] = desktops.close_desktop(handle)

        report["iterations"].append(iter_rec)

    time.sleep(1.0)
    after_snap = _proc_snapshot()
    strays = {name: sorted(after_snap[name] - before_snap[name]) for name in after_snap}
    report["cleanup_verification"] = {
        "notepad_before": sorted(before_snap["notepad.exe"]),
        "charmap_before": sorted(before_snap["charmap.exe"]),
        "strays_after": strays,
        "clean": all(not v for v in strays.values()),
    }

    (run_dir / "results.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps({
        "run_dir": str(run_dir),
        "iterations": len(report["iterations"]),
        "clean": report["cleanup_verification"]["clean"],
        "strays": report["cleanup_verification"]["strays_after"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    if "--child" in sys.argv:
        sys.exit(run_child())
    sys.exit(run_parent())
