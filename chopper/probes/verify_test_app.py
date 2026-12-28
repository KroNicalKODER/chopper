"""B8: Chopper's test app on a hidden desktop. Through the MCP tool layer, scratch DB + config under artifacts/.

Records a Chop on the form (set_value x2, toggle, invoke with a status postcondition) and one post_stroke on the
canvas (pixel diff + "Strokes: 1" label), replays it 3x, then flips the config's chaos switch: the replay fails
at the renamed field and its bundle names the new control.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_test_app.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_test_app")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_REPAIR_HOLD_S"] = "0"

os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.testapp.__main__ import DEFAULT_CONFIG  # noqa: E402

CONFIG = RUN / "form.json"
ZIGZAG = [[20, 20], [80, 150], [140, 20], [200, 150], [260, 20]]
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:400])
    return out


async def ref(s, target, keyword, action=None):
    found = await call(s, "find_elements", target=target, keywords=[keyword])
    matches = [m for r in found["data"]["results"] for m in r["matches"] if not action or action in m["actions"]]
    return matches[0]["ref"] if matches else None


async def record(s):
    await call(s, "record_start", slug="probe-testapp", title="probe: order form + one stroke")
    sid = (await call(s, "start_session"))["data"]["session_id"]
    win = (await call(s, "launch_app", session_id=sid,
                      argv=[sys.executable, "-m", "chopper.testapp", "--config", str(CONFIG)]))["data"]["window"]
    hwnd = win["hwnd"]
    t = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
    tree = await call(s, "get_ui_tree", target=t, debug=True, depth=1, max_nodes=20)
    outline = " ".join(tree["data"].get("outline", []))
    check("UIA sees the form's controls by name on a hidden desktop",
          all(x in outline for x in ('Edit "Customer name"', 'Edit "City"', 'CheckBox "Express shipping"',
                                     'Button "Submit order"', "Pane")))
    await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, t, "Customer name", "value")},
               value="Test Customer")
    await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, t, "City", "value")},
               value="Springfield")
    await call(s, "toggle_control", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, t, "Express shipping")},
               expect_state=1)
    inv = await call(s, "invoke", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, t, "Submit order")},
                     expect={"query": {"name": "Status: order submitted (express)"}, "exists": True})
    check("invoke submitted the form (status label postcondition)", inv["ok"])
    stroke = await call(s, "post_stroke", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, t, "Pane")},
                        points=ZIGZAG)
    check("post_stroke drew on the canvas (pixel diff), evidence verified",
          stroke["ok"] and stroke["data"]["changed_pixels"] > 100 and stroke["evidence_level"] == "verified")
    check("canvas counted the stroke", await ref(s, t, "Strokes: 1") is not None)
    shot = await call(s, "screenshot", session_id=sid, hwnd=hwnd)
    check("screenshot of the filled form and stroke", shot["ok"] and not shot["data"]["blank"])
    await call(s, "end_session", session_id=sid)
    return await call(s, "record_stop")


async def main():
    CONFIG.write_text(DEFAULT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    s = build_server()
    try:
        return await run(s)
    finally:  # a crash must not leave a hidden desktop (and this process) alive
        for sess in (await call(s, "list_sessions"))["data"].get("sessions") or []:
            await call(s, "end_session", session_id=sess["session_id"])


async def run(s):
    rec = await record(s)
    check("recorded 9 steps", rec["ok"] and rec["data"]["steps"] == 9)
    for i in range(3):
        out = await call(s, "replay", slug="probe-testapp")
        check(f"replay {i + 1} green, 0 model calls", out["ok"] and out["data"]["state"] == "completed"
              and out["data"]["model_calls"] == 0 and all(c["ok"] for c in out["data"]["cleanup"]))

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    cfg["chaos"] = True
    CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    out = await call(s, "replay", slug="probe-testapp")
    d = out["error"]["details"] if not out["ok"] else {}
    bundle = json.loads(Path(d["bundle"]).read_text(encoding="utf-8")) if d.get("bundle") else {}
    cands = (d.get("step_error") or {}).get("details", {}).get("candidates", [])
    check("chaos: replay fails at the renamed field (step s003)", not out["ok"] and d.get("failed_step") == "s003")
    check("bundle names the renamed control", any('Edit "Full name"' in c for c in cands) and bundle)
    check("failed run cleaned up", all(c["ok"] for c in d.get("cleanup", [])) and
          not (await call(s, "list_sessions"))["data"].get("sessions"))
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
