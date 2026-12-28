"""Demo 9: a picture drawn stroke by stroke on a hidden desktop, then replayed as a Chop. MCP tool layer, scratch DB.

The test app's canvas-only layout; a refused out-of-bounds stroke reports the canvas size (nothing drawn), then ~25 strokes (house, sun, tree, clouds,
birds) are posted one per post_stroke call. Each stroke must change pixels, the app must count every one, the screenshot
is kept, and the recording must replay green with 0 model calls.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_drawing.py   (cwd = chopper/)
"""
import asyncio
import json
import math
import os
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_drawing")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_REPAIR_HOLD_S"] = "0"

os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.testapp.__main__ import DEFAULT_CONFIG  # noqa: E402

CANVAS = DEFAULT_CONFIG.with_name("canvas.json")
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def circle(cx, cy, r, aspect, n=36, start=0.0, end=2 * math.pi):
    return [(cx + r * math.cos(a), cy + r * aspect * math.sin(a))
            for a in (start + (end - start) * i / n for i in range(n + 1))]


def picture(aspect):
    """Strokes in canvas fractions; aspect = width / height keeps circles round."""
    rect = lambda x0, y0, x1, y1: [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]  # noqa: E731
    strokes = [
        [(0.03, 0.86), (0.97, 0.86)],                          # ground
        rect(0.14, 0.52, 0.44, 0.86),                          # house
        [(0.11, 0.53), (0.29, 0.30), (0.47, 0.53)],            # roof
        rect(0.25, 0.68, 0.32, 0.86),                          # door
        rect(0.35, 0.60, 0.41, 0.68),                          # window
        [(0.38, 0.60), (0.38, 0.68)], [(0.35, 0.64), (0.41, 0.64)],
        [(0.37, 0.402), (0.37, 0.33), (0.40, 0.33), (0.40, 0.441)],  # chimney, standing on the roof
        circle(0.80, 0.20, 0.07, aspect),                      # sun
    ]
    for k in range(8):                                         # rays
        a = k * math.pi / 4
        strokes.append([(0.80 + 0.09 * math.cos(a), 0.20 + 0.09 * aspect * math.sin(a)),
                        (0.80 + 0.13 * math.cos(a), 0.20 + 0.13 * aspect * math.sin(a))])
    strokes += [
        rect(0.635, 0.66, 0.665, 0.86),                        # trunk
        circle(0.65, 0.56, 0.08, aspect),                      # crown
        circle(0.20, 0.16, 0.05, aspect, 18, math.pi, 2 * math.pi),     # cloud, two arcs
        circle(0.30, 0.16, 0.06, aspect, 18, math.pi, 2 * math.pi),
        [(0.15, 0.16), (0.36, 0.16)],
        [(0.50, 0.14), (0.53, 0.18), (0.56, 0.14)],            # birds
        [(0.58, 0.10), (0.61, 0.14), (0.64, 0.10)],
    ]
    return strokes


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    if name != "post_stroke" or not out["ok"]:
        print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:220])
    return out


async def main():
    s = build_server()
    await call(s, "record_start", slug="draw-house", title="demo 9: a house, a sun and a tree")
    sid = (await call(s, "start_session"))["data"]["session_id"]
    try:
        hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", "--config",
                                                                  str(CANVAS)]))["data"]["window"]["hwnd"]
        t = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
        found = await call(s, "find_elements", target=t, keywords=["Pane"])
        canvas = {"ref": found["data"]["results"][0]["matches"][0]["ref"]}
        probe = await call(s, "post_stroke", session_id=sid, hwnd=hwnd, query=canvas, points=[[0, 0], [99999, 0]])
        w, h = probe["error"]["details"]["size"]  # refused: point outside the canvas; nothing drawn, size reported
        strokes = [[[round(x * (w - 1)), round(y * (h - 1))] for x, y in st] for st in picture(w / h)]
        t0, results = time.perf_counter(), []
        for st in strokes:
            results.append(await call(s, "post_stroke", session_id=sid, hwnd=hwnd, query=canvas, points=st))
        per = (time.perf_counter() - t0) / len(strokes)
        check(f"out-of-bounds stroke refused with the canvas size {w}x{h}", not probe["ok"] and w > 500 and h > 300)
        check(f"all {len(strokes)} strokes drew pixels ({per:.2f} s per stroke), evidence verified",
              all(r["ok"] and r["data"]["changed_pixels"] > 0 and r["evidence_level"] == "verified" for r in results))
        total = len(strokes)
        label = await call(s, "find_elements", target=t, keywords=[f"Strokes: {total}"])
        check(f"the app counted {total} strokes", any(r["matches"] for r in label["data"]["results"]))
        shot = await call(s, "screenshot", session_id=sid, hwnd=hwnd)
        check("screenshot of the drawing", shot["ok"] and not shot["data"]["blank"])
        print("picture:", shot["data"].get("path"))
    finally:
        await call(s, "end_session", session_id=sid)
    rec = await call(s, "record_stop")
    check(f"recorded as a Chop ({rec['data']['steps']} steps)", rec["ok"] and rec["data"]["steps"] == total + 4)
    t0 = time.perf_counter()
    rp = await call(s, "replay", slug="draw-house")
    check(f"replay redrew it: green, 0 model calls ({time.perf_counter() - t0:.1f} s)",
          rp["ok"] and rp["data"]["state"] == "completed" and rp["data"]["model_calls"] == 0)
    check("no session left open", not (await call(s, "list_sessions"))["data"]["sessions"])
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
