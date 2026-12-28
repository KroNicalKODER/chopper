"""Round 2 input-injection probe for an INACTIVE Win32 named desktop.

Extends round 1 (probes/input_probe.py) with the remaining candidate methods:
UIA patterns (no input), extra keyboard messages, message-based mouse clicks at
grid coordinates, and OS pointer/touch injection. Reuses round 1's helpers and
parent/child orchestration verbatim; every verdict comes from reading target
state back, never from an API return value.

Rerun:  <venv>\\Scripts\\python.exe probes\\input_probe_r2.py   (cwd = chopper/)
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time
import winreg
from pathlib import Path

import win32api
import win32con
import win32event
import win32gui
import win32process

import input_probe as ip
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.surfaces.desktop.winapi import capture, desktops, process

ITERATIONS = 2
CHILD_TIMEOUT_MS = 120_000

_user32 = ctypes.WinDLL("user32", use_last_error=True)

WM_UNICHAR = 0x0109
WM_IME_CHAR = 0x0286
WM_MOUSEMOVE = 0x0200
WM_COMMAND = 0x0111
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
BM_GETCHECK = 0x00F0
BN_CLICKED = 0
UNICODE_NOCHAR = 0xFFFF
VK_CONTROL = 0x11
VK_A = 0x41

_user32.GetKeyboardState.argtypes = [ctypes.c_void_p]
_user32.GetKeyboardState.restype = wt.BOOL
_user32.SetKeyboardState.argtypes = [ctypes.c_void_p]
_user32.SetKeyboardState.restype = wt.BOOL


def _verdict(passed: bool, **extra) -> dict:
    return {"verdict": "PASS" if passed else "FAIL", **extra}


# ============================ Notepad keyboard-message methods ============================

def _type_wm_char(editor_hwnd: int, text: str) -> None:
    for ch in text:
        ip._PostNum(editor_hwnd, ip.WM_CHAR, ord(ch), 0)


def _run_notepad_r2(top: int, editor_hwnd: int | None, settle: float = 0.6) -> dict:
    results: dict[str, dict] = {}

    def read() -> str:
        time.sleep(settle)
        text, _ = ip._read_notepad(top)
        return text

    if not editor_hwnd:
        for k in ("K7_wm_unichar", "K8_wm_ime_char", "K9_shortcut_attach", "K9_shortcut_noattach"):
            results[k] = _verdict(False, error="no editor HWND")
        return results

    # K7 WM_UNICHAR. First probe UNICODE_NOCHAR support, then post real chars.
    m = ip.rand_marker("K7")
    try:
        supports = ip._SendNum(editor_hwnd, WM_UNICHAR, UNICODE_NOCHAR, 0)
        for ch in m:
            ip._PostNum(editor_hwnd, WM_UNICHAR, ord(ch), 0)
        results["K7_wm_unichar"] = _verdict(
            m in read(), unichar_nochar_reply=int(supports), marker=m)
    except Exception as exc:
        results["K7_wm_unichar"] = _verdict(False, error=f"{type(exc).__name__}: {exc}", marker=m)

    # K8 WM_IME_CHAR
    m = ip.rand_marker("K8")
    try:
        for ch in m:
            ip._PostNum(editor_hwnd, WM_IME_CHAR, ord(ch), 0)
        results["K8_wm_ime_char"] = _verdict(m in read(), marker=m)
    except Exception as exc:
        results["K8_wm_ime_char"] = _verdict(False, error=f"{type(exc).__name__}: {exc}", marker=m)

    # K9 Ctrl+A then 'Z' via posted key messages, with and without AttachThreadInput.
    # Precondition set with the proven WM_CHAR path; PASS means doc == exactly 'Z'.
    results["K9_shortcut_attach"] = _k9_shortcut(top, editor_hwnd, read, attach=True)
    results["K9_shortcut_noattach"] = _k9_shortcut(top, editor_hwnd, read, attach=False)
    return results


def _k9_shortcut(top: int, editor_hwnd: int, read, attach: bool) -> dict:
    cur_tid = win32api.GetCurrentThreadId()
    tgt_tid, _pid = win32process.GetWindowThreadProcessId(editor_hwnd)
    seed = "SEED" + ("A" if attach else "N")
    attached = False
    saved = None
    try:
        # Reset the document to a known seed via the proven WM_CHAR path.
        try:
            app = __import__("pywinauto").Application(backend="uia").connect(handle=top, timeout=10)
            win = app.window(handle=top)
            editor = next((c for c in win.descendants()
                           if c.element_info.name == "Text editor"), None)
            if editor is not None:
                editor.iface_value.SetValue("")
        except Exception:
            pass
        _type_wm_char(editor_hwnd, seed)
        pre = read()

        if attach:
            win32process.AttachThreadInput(cur_tid, tgt_tid, True)  # pywin32: None on success, raises on fail
            attached = True
            buf = (ctypes.c_ubyte * 256)()
            if _user32.GetKeyboardState(buf):
                saved = bytes(buf)
                buf[VK_CONTROL] = 0x80  # Ctrl held
                _user32.SetKeyboardState(buf)

        ip._PostNum(editor_hwnd, WM_KEYDOWN, VK_A, 0)
        ip._PostNum(editor_hwnd, WM_KEYUP, VK_A, 0)
        ip._PostNum(editor_hwnd, ip.WM_CHAR, ord("Z"), 0)
        post = read()
        return _verdict(post.strip() == "Z", attach_requested=attach, attached=attached,
                        seed_readback=repr(pre), after=repr(post))
    except Exception as exc:
        return _verdict(False, error=f"{type(exc).__name__}: {exc}", attach_requested=attach)
    finally:
        if saved is not None:
            restore = (ctypes.c_ubyte * 256)(*saved)
            _user32.SetKeyboardState(restore)
        if attached:
            try:
                win32process.AttachThreadInput(cur_tid, tgt_tid, False)
            except Exception:
                pass


# ============================ charmap methods ============================

def _charmap_children(top: int) -> list[dict]:
    kids: list[int] = []
    try:
        win32gui.EnumChildWindows(top, lambda h, _: (kids.append(h), True)[1], None)
    except Exception:
        pass
    out = []
    for h in kids:
        try:
            r = win32gui.GetClientRect(h)
            out.append({
                "hwnd": h,
                "class": win32gui.GetClassName(h),
                "text": win32gui.GetWindowText(h),
                "id": win32gui.GetDlgCtrlID(h),
                "client_w": r[2] - r[0],
                "client_h": r[3] - r[1],
            })
        except Exception:
            pass
    return out


def _pick_grid(children: list[dict], exclude: set[int]) -> dict | None:
    cands = [c for c in children if c["hwnd"] not in exclude
             and c["client_w"] > 50 and c["client_h"] > 50]
    return max(cands, key=lambda c: c["client_w"] * c["client_h"], default=None)


def _grid_click(grid_hwnd: int, send: bool, move: bool) -> None:
    r = win32gui.GetClientRect(grid_hwnd)
    x, y = (r[2] - r[0]) // 2, (r[3] - r[1]) // 2  # center => a printable glyph
    lp = ip._lparam_xy(x, y)
    poke = ip._SendNum if send else ip._PostNum
    if move:
        poke(grid_hwnd, WM_MOUSEMOVE, 0, lp)
    poke(grid_hwnd, ip.WM_LBUTTONDOWN, ip.MK_LBUTTON, lp)
    poke(grid_hwnd, ip.WM_LBUTTONUP, 0, lp)


def _copy_via(top: int, edit: int, grid_hwnd: int, select_hwnd: int,
              grid_click, trigger, label: str, sel_static: int | None = None) -> dict:
    """Clear edit, select a grid glyph, fire the copy trigger, read edit back.

    sel_static is charmap's 'Selected Character' label (id 501): if its text does
    not change after the grid click, the coordinate click never registered.
    """
    try:
        sel_before = ip.get_text(sel_static) if sel_static else None
        ip.set_text(edit, "")
        time.sleep(0.2)
        grid_click(grid_hwnd)
        time.sleep(0.3)
        sel_after = ip.get_text(sel_static) if sel_static else None
        trigger()
        time.sleep(0.5)
        after = ip.get_text(edit)
        return _verdict(len(after) > 0, label=label, grid_hwnd=grid_hwnd,
                        select_hwnd=select_hwnd, sel_static_before=sel_before,
                        sel_static_after=sel_after, edit_text_repr=repr(after))
    except Exception as exc:
        return _verdict(False, error=f"{type(exc).__name__}: {exc}", label=label)


def _legacy_dodefault(adv: int, el, check) -> dict:
    """U3: LegacyIAccessible via pywinauto if present, else MSAA accDoDefaultAction."""
    before = check(adv)
    if el is not None and hasattr(el, "iface_legacy_iaccessible"):
        try:
            el.iface_legacy_iaccessible.DoDefaultAction()
            time.sleep(0.4)
            after = check(adv)
            ip._SendNum(adv, ip.BM_CLICK, 0, 0)  # restore
            return _verdict(after != before, via="pywinauto iface_legacy_iaccessible",
                            check_before=before, check_after=after)
        except Exception as exc:
            return _verdict(False, error=f"{type(exc).__name__}: {exc}",
                            via="pywinauto iface_legacy_iaccessible")
    try:
        import comtypes.client
        comtypes.client.GetModule("oleacc.dll")
        from comtypes.gen.Accessibility import IAccessible
        OBJID_CLIENT = 0xFFFFFFFC
        pacc = ctypes.POINTER(IAccessible)()
        ctypes.oledll.oleacc.AccessibleObjectFromWindow(
            wt.HWND(adv), ctypes.c_uint(OBJID_CLIENT),
            ctypes.byref(IAccessible._iid_), ctypes.byref(pacc))
        pacc.accDoDefaultAction(0)  # CHILDID_SELF
        time.sleep(0.4)
        after = check(adv)
        ip._SendNum(adv, ip.BM_CLICK, 0, 0)  # restore
        return _verdict(after != before, via="MSAA AccessibleObjectFromWindow.accDoDefaultAction",
                        check_before=before, check_after=after)
    except Exception as exc:
        return _verdict(False, error=f"{type(exc).__name__}: {exc}", via="MSAA")


def _run_charmap_r2(top: int) -> dict:
    results: dict[str, dict] = {}
    controls = ip._enum_charmap_controls(top)
    children = _charmap_children(top)
    edit, select_hwnd, adv = controls["edit"], controls["select"], controls["advanced"]
    exclude = {h for h in (edit, select_hwnd, adv) if h}
    grid = _pick_grid(children, exclude)
    sel_static = next((c["hwnd"] for c in children if c["id"] == 501), None)
    results["_controls"] = dict(controls)
    results["_children"] = children
    results["_grid"] = grid

    # ---- UIA element lookups (no input) ----
    uia_elems: dict[int, object] = {}
    try:
        from pywinauto import Application
        app = Application(backend="uia").connect(handle=top, timeout=10)
        win = app.window(handle=top)
        for c in win.descendants():
            h = c.element_info.handle
            if h:
                uia_elems.setdefault(int(h), c)
    except Exception as exc:
        results["_uia_connect_error"] = f"{type(exc).__name__}: {exc}"

    def check(h):
        return ip._SendNum(h, BM_GETCHECK, 0, 0) if h else None

    # U1 TogglePattern.Toggle on 'Advanced view'
    if adv and adv in uia_elems:
        try:
            el = uia_elems[adv]
            before_t = el.iface_toggle.CurrentToggleState
            before_c = check(adv)
            el.iface_toggle.Toggle()
            time.sleep(0.4)
            after_t = el.iface_toggle.CurrentToggleState
            after_c = check(adv)
            el.iface_toggle.Toggle()  # restore
            results["U1_toggle_pattern"] = _verdict(
                after_c != before_c, toggle_before=int(before_t), toggle_after=int(after_t),
                check_before=before_c, check_after=after_c)
        except Exception as exc:
            results["U1_toggle_pattern"] = _verdict(False, error=f"{type(exc).__name__}: {exc}")
    else:
        results["U1_toggle_pattern"] = _verdict(False, error="checkbox not in UIA tree")

    # U3 LegacyIAccessible.DoDefaultAction / MSAA accDoDefaultAction on 'Advanced view'
    if adv:
        results["U3_legacy_dodefaultaction"] = _legacy_dodefault(adv, uia_elems.get(adv), check)
    else:
        results["U3_legacy_dodefaultaction"] = _verdict(False, error="no checkbox target")

    # U4 SelectionItemPattern.Select on a grid cell, IF the grid exposes items via UIA
    try:
        grid_el = uia_elems.get(grid["hwnd"]) if grid else None
        if grid_el is None:
            results["U4_selectionitem"] = _verdict(
                False, error="grid HWND not present as a UIA element", grid=grid)
        else:
            kids = grid_el.children()
            if not kids:
                results["U4_selectionitem"] = _verdict(
                    False, error="grid exposes no UIA child items",
                    grid_control_type=grid_el.element_info.control_type)
            else:
                target = kids[len(kids) // 2]
                target.iface_selection_item.Select()
                time.sleep(0.3)
                ip._SendNum(select_hwnd, ip.BM_CLICK, 0, 0) if select_hwnd else None
                time.sleep(0.4)
                after = ip.get_text(edit) if edit else ""
                results["U4_selectionitem"] = _verdict(
                    len(after) > 0, child_count=len(kids), edit_text_repr=repr(after))
    except Exception as exc:
        results["U4_selectionitem"] = _verdict(False, error=f"{type(exc).__name__}: {exc}")

    # ---- message-based grid clicks + copy ----
    if edit and select_hwnd and grid:
        gh = grid["hwnd"]

        # M6 PostMessage LBUTTONDOWN/UP at grid center, then BM_CLICK Select
        results["M6_post_grid_bm_select"] = _copy_via(
            top, edit, gh, select_hwnd,
            lambda g: _grid_click(g, send=False, move=False),
            lambda: ip._SendNum(select_hwnd, ip.BM_CLICK, 0, 0), "M6", sel_static)

        # M6b SendMessage with an initial WM_MOUSEMOVE, then BM_CLICK Select
        results["M6b_send_grid_bm_select"] = _copy_via(
            top, edit, gh, select_hwnd,
            lambda g: _grid_click(g, send=True, move=True),
            lambda: ip._SendNum(select_hwnd, ip.BM_CLICK, 0, 0), "M6b", sel_static)

        # U2 InvokePattern.Invoke on Select after a grid glyph is selected
        def invoke_select():
            el = uia_elems.get(select_hwnd)
            if el is None:
                raise RuntimeError("Select button not in UIA tree")
            el.iface_invoke.Invoke()
        results["U2_invoke_select"] = _copy_via(
            top, edit, gh, select_hwnd,
            lambda g: _grid_click(g, send=False, move=False), invoke_select, "U2", sel_static)

        # K10 WM_COMMAND(BN_CLICKED, id) to the dialog, after a grid glyph is selected
        cid = win32gui.GetDlgCtrlID(select_hwnd)

        def wm_command():
            ip._PostNum(top, WM_COMMAND, ((BN_CLICKED << 16) | (cid & 0xFFFF)), select_hwnd)
        results["K10_wm_command"] = _copy_via(
            top, edit, gh, select_hwnd,
            lambda g: _grid_click(g, send=False, move=False), wm_command, "K10", sel_static)
    else:
        for k in ("M6_post_grid_bm_select", "M6b_send_grid_bm_select",
                  "U2_invoke_select", "K10_wm_command"):
            results[k] = _verdict(False, error=f"missing edit/select/grid "
                                               f"(edit={edit}, select={select_hwnd}, grid={bool(grid)})")

    # ---- OS pointer / touch injection (expected FAIL on an inactive desktop) ----
    if adv:
        rect = win32gui.GetWindowRect(adv)
        sx, sy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        results["M7_synthetic_pointer"] = _inject_synthetic(adv, sx, sy, check)
        results["M8_touch_injection"] = _inject_touch(adv, sx, sy, check)
    else:
        results["M7_synthetic_pointer"] = _verdict(False, error="no checkbox target")
        results["M8_touch_injection"] = _verdict(False, error="no checkbox target")

    return results


# ---- pointer/touch structs (minimal; these calls are expected to fail here) ----

class _POINTER_INFO(ctypes.Structure):
    _fields_ = [("pointerType", wt.DWORD), ("pointerId", wt.UINT), ("frameId", wt.UINT),
                ("pointerFlags", wt.DWORD), ("sourceDevice", wt.HANDLE), ("hwndTarget", wt.HWND),
                ("ptPixelLocation", wt.POINT), ("ptHimetricLocation", wt.POINT),
                ("ptPixelLocationRaw", wt.POINT), ("ptHimetricLocationRaw", wt.POINT),
                ("dwTime", wt.DWORD), ("historyCount", wt.UINT), ("InputData", ctypes.c_int32),
                ("dwKeyStates", wt.DWORD), ("PerformanceCount", ctypes.c_uint64),
                ("ButtonChangeType", ctypes.c_int)]


class _POINTER_TOUCH_INFO(ctypes.Structure):
    _fields_ = [("pointerInfo", _POINTER_INFO), ("touchFlags", wt.DWORD), ("touchMask", wt.DWORD),
                ("rcContact", wt.RECT), ("rcContactRaw", wt.RECT),
                ("orientation", wt.UINT), ("pressure", wt.UINT)]


class _POINTER_TYPE_INFO(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("touchInfo", _POINTER_TOUCH_INFO)]
    _fields_ = [("type", wt.DWORD), ("u", _U)]


PT_TOUCH = 2
POINTER_FLAG_DOWN = 0x00010000
POINTER_FLAG_INRANGE = 0x00000002
POINTER_FLAG_INCONTACT = 0x00000004
TOUCH_FEEDBACK_DEFAULT = 0x1


def _make_touch(sx: int, sy: int, hwnd: int) -> _POINTER_TOUCH_INFO:
    ti = _POINTER_TOUCH_INFO()
    ti.pointerInfo.pointerType = PT_TOUCH
    ti.pointerInfo.pointerId = 0
    ti.pointerInfo.pointerFlags = POINTER_FLAG_DOWN | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT
    ti.pointerInfo.hwndTarget = hwnd
    ti.pointerInfo.ptPixelLocation = wt.POINT(sx, sy)
    ti.touchMask = 0
    return ti


def _inject_synthetic(adv: int, sx: int, sy: int, check) -> dict:
    try:
        _user32.CreateSyntheticPointerDevice.argtypes = [ctypes.c_int, wt.ULONG, ctypes.c_int]
        _user32.CreateSyntheticPointerDevice.restype = ctypes.c_void_p
        _user32.InjectSyntheticPointerInput.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
        _user32.InjectSyntheticPointerInput.restype = wt.BOOL
        _user32.DestroySyntheticPointerDevice.argtypes = [ctypes.c_void_p]
    except AttributeError as exc:
        return _verdict(False, error=f"API unavailable: {exc}")

    before = check(adv)
    ctypes.set_last_error(0)
    device = _user32.CreateSyntheticPointerDevice(PT_TOUCH, 1, 1)
    create_err = ctypes.get_last_error()
    if not device:
        return _verdict(False, create_device=False, last_error=create_err,
                        error=str(ctypes.WinError(create_err)))
    try:
        pti = _POINTER_TYPE_INFO()
        pti.type = PT_TOUCH
        pti.u.touchInfo = _make_touch(sx, sy, adv)
        ctypes.set_last_error(0)
        ok = _user32.InjectSyntheticPointerInput(device, ctypes.byref(pti), 1)
        inj_err = ctypes.get_last_error()
        time.sleep(0.3)
        after = check(adv)
        return _verdict(after != before, create_device=True, inject_ok=bool(ok),
                        last_error=inj_err, check_before=before, check_after=after,
                        note="effect verified by checkbox state, not by return value")
    finally:
        try:
            _user32.DestroySyntheticPointerDevice(device)
        except Exception:
            pass


def _inject_touch(adv: int, sx: int, sy: int, check) -> dict:
    try:
        _user32.InitializeTouchInjection.argtypes = [wt.UINT, wt.DWORD]
        _user32.InitializeTouchInjection.restype = wt.BOOL
        _user32.InjectTouchInput.argtypes = [wt.UINT, ctypes.c_void_p]
        _user32.InjectTouchInput.restype = wt.BOOL
    except AttributeError as exc:
        return _verdict(False, error=f"API unavailable: {exc}")

    before = check(adv)
    ctypes.set_last_error(0)
    init = _user32.InitializeTouchInjection(1, TOUCH_FEEDBACK_DEFAULT)
    init_err = ctypes.get_last_error()
    ti = _make_touch(sx, sy, adv)
    ctypes.set_last_error(0)
    ok = _user32.InjectTouchInput(1, ctypes.byref(ti))
    inj_err = ctypes.get_last_error()
    time.sleep(0.3)
    after = check(adv)
    return _verdict(after != before, init_ok=bool(init), init_error=init_err,
                    inject_ok=bool(ok), inject_error=inj_err,
                    check_before=before, check_after=after,
                    note="effect verified by checkbox state, not by return value")


# ============================ CHILD ============================

def run_child() -> int:
    run_dir = Path(os.environ[ip.ENV_RUN_DIR])
    expected = os.environ.get(ip.ENV_DESKTOP, "")
    iteration = os.environ.get(ip.ENV_ITER, "0")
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

    before = ip._enum_all()
    for exe, _substr, key in ((ip.NOTEPAD, "Notepad", "notepad"), (ip.CHARMAP, "Character Map", "charmap")):
        try:
            handle, pid = process.launch([exe], actual)
            win32api.CloseHandle(handle)
            out["launched_pids"].append({"exe": key, "launcher_pid": pid})
        except Exception as exc:
            out.setdefault("launch_errors", {})[key] = f"{type(exc).__name__}: {exc}"

    notepad_win = ip._discover_window(before, "Notepad")
    charmap_win = ip._discover_window(before, "Character Map")
    out["notepad_window"] = notepad_win
    out["charmap_window"] = charmap_win
    for w in (notepad_win, charmap_win):
        if w:
            out["window_pids"].append(w["pid"])

    methods: dict[str, dict] = {}
    try:
        if notepad_win:
            top = notepad_win["hwnd"]
            _text0, editor_hwnd = ip._read_notepad(top)
            out["notepad_editor_hwnd"] = editor_hwnd
            try:
                methods["notepad"] = _run_notepad_r2(top, editor_hwnd)
            except Exception as exc:
                methods["notepad"] = {"error": f"{type(exc).__name__}: {exc}"}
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
                methods["charmap"] = _run_charmap_r2(top)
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
        for w in (notepad_win, charmap_win):
            if w and win32gui.IsWindow(w["hwnd"]):
                try:
                    win32gui.PostMessage(w["hwnd"], win32con.WM_CLOSE, 0, 0)
                except Exception:
                    pass
        (run_dir / f"child_iter{iteration}.json").write_text(
            json.dumps(out, indent=2, default=str), encoding="utf-8")
    return 0


# ============================ PARENT ============================

def _edition_info() -> dict:
    keys = ("EditionID", "ProductName", "DisplayVersion", "CurrentBuild")
    out: dict[str, object] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            for name in keys:
                try:
                    out[name] = winreg.QueryValueEx(k, name)[0]
                except FileNotFoundError:
                    out[name] = None
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    # Session-based interactive approaches are gated by edition; report, do not enable.
    edition = str(out.get("EditionID", "")).lower()
    out["windows_sandbox_available"] = edition in {"professional", "enterprise", "education"}
    out["hyperv_available"] = edition in {"professional", "enterprise", "education"}
    out["note"] = ("Windows Sandbox / Hyper-V / loopback-RDP would give a real input "
                   "desktop but require enabling optional features or admin; none enabled here.")
    return out


def run_parent() -> int:
    from chopper.core.paths import ARTIFACTS_DIR

    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_dir = ARTIFACTS_DIR / f"{stamp}_input_probe_r2"
    run_dir.mkdir(parents=True, exist_ok=True)

    import psutil  # noqa: F401
    before_snap = ip._proc_snapshot()

    script = str(Path(__file__).resolve())
    report: dict = {"run_dir": str(run_dir), "iterations": [], "python": sys.executable,
                    "environment": _edition_info()}

    for i in range(1, ITERATIONS + 1):
        desktop_name = f"ChopperProbeR2_{stamp}_{i}"
        iter_rec: dict = {"iteration": i, "desktop": desktop_name}
        handle = desktops.create_desktop(desktop_name)
        env = dict(os.environ)
        env[ip.ENV_RUN_DIR] = str(run_dir)
        env[ip.ENV_DESKTOP] = desktop_name
        env[ip.ENV_ITER] = str(i)
        env["PYTHONUTF8"] = "1"
        env["PYTHONPATH"] = str(Path(script).parent) + os.pathsep + env.get("PYTHONPATH", "")

        child_handle = None
        try:
            child_handle, child_pid = process.launch(
                [sys.executable, script, "--child"], desktop_name, env=env)
            iter_rec["child_pid"] = child_pid
            waited = win32event.WaitForSingleObject(child_handle, CHILD_TIMEOUT_MS)
            iter_rec["child_exit"] = "signaled" if waited == win32event.WAIT_OBJECT_0 else f"wait={waited}"
            if waited != win32event.WAIT_OBJECT_0:
                ip._terminate_pid(child_pid)
        finally:
            child_json = run_dir / f"child_iter{i}.json"
            if child_json.exists():
                iter_rec["result"] = json.loads(child_json.read_text(encoding="utf-8"))
            else:
                iter_rec["result"] = {"error": "child produced no JSON"}

            killed = []
            res = iter_rec.get("result", {})
            pids = {w["pid"] for w in [res.get("notepad_window"), res.get("charmap_window")] if w}
            pids |= {lp["launcher_pid"] for lp in res.get("launched_pids", [])}
            time.sleep(1.0)
            for pid in pids:
                killed.append({"pid": pid, "terminated": ip._terminate_pid(pid)})
            iter_rec["cleanup_terminated"] = killed
            if child_handle:
                win32api.CloseHandle(child_handle)
            iter_rec["desktop_closed"] = desktops.close_desktop(handle)

        report["iterations"].append(iter_rec)

    time.sleep(1.0)
    after_snap = ip._proc_snapshot()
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
        "edition": report["environment"].get("EditionID"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    if "--child" in sys.argv:
        sys.exit(run_child())
    sys.exit(run_parent())
