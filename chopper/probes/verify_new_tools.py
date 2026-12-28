"""Throwaway check: post_text, set_control_text, toggle_control, invoke MSAA fallback.

Runs through the real engine path (isolated session + WorkerClient). Never
touches the Default desktop. Prints a PASS/FAIL line per check; never the text.
"""
from __future__ import annotations

import json
import random
import sys
import time

import psutil

import os
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.core.paths import ARTIFACTS_DIR
from chopper.surfaces.desktop import session as sessions
from chopper.surfaces.desktop.protocol import Op

WATCH = {"notepad.exe", "charmap.exe"}
CHARMAP = r"C:\Windows\System32\charmap.exe"
EDITOR = {"name": "Text editor"}
COPY_EDIT = {"name": "Characters to copy", "control_type": "Edit"}
ADVANCED = {"name": "Advanced view", "control_type": "CheckBox"}
GRID = {"name": "Character Grid", "control_type": "Pane"}
FONT_COMBO = {"name": "Font :", "control_type": "ComboBox"}

checks: list[dict] = []
run_pids: set[int] = set()


def snapshot() -> set[int]:
    return {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() in WATCH}


def record(name: str, result: dict, passed: bool, **extra) -> dict:
    error = result.get("error") or None
    checks.append(
        {
            "name": name,
            "ok": result.get("ok"),
            "passed": bool(passed),
            "resolved_by": result.get("resolved_by"),
            "evidence_level": result.get("evidence_level"),
            "error": {"code": error["code"], "message": error["message"]} if error else None,
            **extra,
        }
    )
    print(f"{'PASS' if passed else 'FAIL'} {name} ok={result.get('ok')} "
          f"resolved_by={result.get('resolved_by')} level={result.get('evidence_level')} "
          f"{('error=' + error['code'] + ': ' + error['message']) if error else ''} "
          f"{json.dumps(extra) if extra else ''}")
    return result


def find_unhandled(node: dict) -> dict | None:
    for child in node.get("children") or []:
        if child.get("name") and child.get("handle") is None:
            return child
        found = find_unhandled(child)
        if found:
            return found
    return None


def launch(call, argv: list[str]) -> int:
    r = call(Op.LAUNCH_APP, {"argv": argv}, 90)
    window = (r.get("data") or {}).get("window") or {}
    windows = (r.get("data") or {}).get("windows") or []
    run_pids.update(p for p in [(r.get("data") or {}).get("launcher_pid")] + [w["pid"] for w in windows] if p)
    record(f"launch {argv[0]}", r, r.get("ok") and bool(window),
           launcher_pid=(r.get("data") or {}).get("launcher_pid"), window_pid=window.get("pid"),
           windows_discovered=len(windows))
    if not window:
        raise RuntimeError(f"{argv[0]} produced no window")
    return window["hwnd"]


def main() -> int:
    before = snapshot()
    out_dir = ARTIFACTS_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_verify_new_tools"
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"pre-existing notepad/charmap pids: {sorted(before)}")

    s = sessions.start_session(isolated=True)
    print(f"session {s.session_id} desktop={s.desktop_name} run_dir={s.run_dir}")

    def call(op, params, timeout=120.0):
        return s.client.call(op, params, timeout=timeout)

    cleanup: dict = {}
    try:
        np_hwnd = launch(call, ["notepad.exe"])
        r = call(Op.WAIT_FOR_ELEMENT, {"hwnd": np_hwnd, "query": EDITOR, "timeout": 20})
        record("notepad wait 'Text editor'", r, r.get("ok"))

        # Before posting, so the chosen tab title does not contain the marker.
        tree = call(Op.GET_UI_TREE, {"hwnd": np_hwnd, "depth": 6}, 180)
        node = find_unhandled((tree.get("data") or {}).get("tree") or {})
        if node:
            q = {"name": node["name"], "control_type": node["control_type"]}
            r = call(Op.POST_TEXT, {"hwnd": np_hwnd, "query": q, "text": "x"})
            msg = ((r.get("error") or {}).get("message") or "")
            record("NEGATIVE post_text no-own-HWND element", r,
                   not r.get("ok") and "HWND" in msg
                   and str(r.get("resolved_by")).endswith("+wm_char")
                   and r.get("evidence_level") is not None, target=q)
        else:
            record("NEGATIVE post_text no-own-HWND element", {"ok": None}, False,
                   note="no named element without handle found")

        # Includes a BMP accent and a non-BMP emoji to exercise surrogate-pair posting.
        marker = f"CHOP{random.randint(100000, 999999)}\u00e9\U0001F600"
        r = call(Op.POST_TEXT, {"hwnd": np_hwnd, "query": EDITOR, "text": marker})
        d = r.get("data") or {}
        record("post_text notepad marker", r,
               r.get("ok") and d.get("verified_by") and str(r.get("resolved_by")).endswith("+wm_char")
               and r.get("evidence_level") == "verified",
               posted_units=d.get("posted_units"), verified_by=d.get("verified_by"),
               element_hwnd=d.get("element_hwnd"))

        for label, bad in (("control char", "a\x01b"), ("newline", "a\nb")):
            r = call(Op.POST_TEXT, {"hwnd": np_hwnd, "query": EDITOR, "text": bad})
            record(f"NEGATIVE post_text {label}", r,
                   not r.get("ok") and (r.get("error") or {}).get("code") == "POLICY")

        # Clear the document so Notepad closes without a save prompt or restored tab.
        r = call(Op.SET_VALUE, {"hwnd": np_hwnd, "query": EDITOR, "value": ""})
        record("notepad clear via set_value", r, r.get("ok"))

        cm_hwnd = launch(call, [CHARMAP])
        cm_marker = f"CM{random.randint(100000, 999999)}"
        r = call(Op.SET_CONTROL_TEXT, {"hwnd": cm_hwnd, "query": COPY_EDIT, "text": cm_marker})
        d = r.get("data") or {}
        record("set_control_text charmap exact", r,
               r.get("ok") and d.get("verified_by") == "wm_gettext_exact"
               and d.get("length") == len(cm_marker) and r.get("evidence_level") == "verified",
               length=d.get("length"), verified_by=d.get("verified_by"))

        r = call(Op.TOGGLE_CONTROL, {"hwnd": cm_hwnd, "query": ADVANCED})
        d = r.get("data") or {}
        record("toggle_control 0->1", r, r.get("ok") and d.get("before") == 0 and d.get("after") == 1
               and r.get("evidence_level") == "verified",
               before=d.get("before"), after=d.get("after"), states=d.get("states"))

        r = call(Op.TOGGLE_CONTROL, {"hwnd": cm_hwnd, "query": ADVANCED, "expect_state": 0})
        d = r.get("data") or {}
        record("toggle_control expect_state=0", r, r.get("ok") and d.get("after") == 0,
               before=d.get("before"), after=d.get("after"), toggles=d.get("toggles"))

        # 'Advanced view' exposes InvokePattern, so the fallback must NOT be taken there.
        expect = {"query": ADVANCED, "toggle_state_equals": 1}
        for fallback in (False, True):
            r = call(Op.INVOKE, {"hwnd": cm_hwnd, "query": ADVANCED, "expect": expect,
                                 "msaa_fallback": fallback})
            v = (r.get("data") or {}).get("verification") or {}
            record(f"invoke 'Advanced view' msaa_fallback={fallback} -> UIA path", r,
                   r.get("ok") and str(r.get("resolved_by")).endswith("+uia_invoke_pattern"),
                   verification={k: v.get(k) for k in ("property", "expected", "observed")})
            r = call(Op.TOGGLE_CONTROL, {"hwnd": cm_hwnd, "query": ADVANCED, "expect_state": 0})
            record("restore 'Advanced view' to 0", r, r.get("ok") and (r.get("data") or {}).get("after") == 0)

        # 'Character Grid' has no InvokePattern: exercises the MSAA path. Its default
        # action is a no-op, so 'exists' is the only postcondition available here.
        grid_expect = {"query": GRID, "exists": True}
        r = call(Op.INVOKE, {"hwnd": cm_hwnd, "query": GRID, "expect": grid_expect})
        hint = ((r.get("error") or {}).get("details") or {}).get("hint")
        record("invoke 'Character Grid' default (no fallback) -> ok=false + hint", r,
               not r.get("ok") and bool(hint), hint=hint)
        r = call(Op.INVOKE, {"hwnd": cm_hwnd, "query": GRID, "expect": grid_expect, "msaa_fallback": True})
        record("invoke 'Character Grid' msaa_fallback=true -> MSAA path", r,
               r.get("ok") and str(r.get("resolved_by")).endswith("+msaa_default_action")
               and r.get("evidence_level") == "unproven")
        r = call(Op.INVOKE, {"hwnd": cm_hwnd, "query": FONT_COMBO,
                             "expect": {"query": FONT_COMBO, "exists": True}, "msaa_fallback": True})
        record("NEGATIVE invoke 'Font' ComboBox msaa -> ok=false UIA", r,
               not r.get("ok") and (r.get("error") or {}).get("code") == "UIA"
               and str(r.get("resolved_by")).endswith("+msaa_default_action"))
    except Exception as exc:
        record("unexpected exception", {"ok": False}, False, exception=f"{type(exc).__name__}: {exc}")
    finally:
        cleanup = sessions.end_session(s.session_id)
        closes = ((cleanup["steps"]["worker_shutdown"].get("detail") or {}).get("cleanup")) or []
        record("end_session all_ok + every owned window closed", {"ok": cleanup["all_ok"]},
               cleanup["all_ok"] and all(c["ok"] for c in closes),
               steps={k: v["ok"] for k, v in cleanup["steps"].items()},
               windows_closed=[c["ok"] for c in closes])

    time.sleep(2.0)
    strays = snapshot() - before
    terminated = []
    for pid in sorted(strays & run_pids):
        try:
            psutil.Process(pid).terminate()
            terminated.append(pid)
        except psutil.NoSuchProcess:
            pass
    time.sleep(1.0)
    remaining = sorted(snapshot() - before)
    record("no stray notepad/charmap processes", {"ok": not remaining}, not remaining,
           strays_after_end_session=sorted(strays), terminated=terminated, remaining=remaining)

    summary = {"session_id": s.session_id, "run_dir": str(s.run_dir), "checks": checks,
               "cleanup": cleanup, "all_passed": all(c["passed"] for c in checks)}
    (out_dir / "results.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    print(f"results: {out_dir / 'results.json'}")
    print("ALL PASSED" if summary["all_passed"] else "SOME CHECKS FAILED")
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
