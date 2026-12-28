"""Record once, replay 3x without model calls, break the page, roll back. Through the MCP tool layer.

Surfaces: terminal (run_command), desktop (the test app on a hidden desktop, set_value by ref),
browser (local page, browser_type by ref). Uses a scratch DB under artifacts/, never data/chopper.db.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_record_replay.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_record_replay")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_REPAIR_HOLD_S"] = "0"  # this probe covers the no-hold path: clean up at once

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402

from chopper.testapp.__main__ import DEFAULT_CONFIG  # noqa: E402

APP_CONFIG = RUN / "form.json"  # the test app, not Notepad: Notepad restores earlier windows across runs (tasks.md)
APP_CONFIG.write_text(DEFAULT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")

PAGE = "<!doctype html><title>Chopper form</title><label>{label} <input aria-label='{label}'></label>"
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def serve(label):
    (RUN / "web").mkdir(exist_ok=True)
    (RUN / "web" / "index.html").write_text(PAGE.format(label=label), encoding="utf-8")


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']}" + ("" if out["ok"] else f" {json.dumps(out['error'])[:600]}"))
    return out


def pick(found, action):
    return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if action in m["actions"])


async def record(s, url, slug):
    await call(s, "record_start", slug=slug, title="probe: terminal + test app + browser")
    await call(s, "run_command", argv=[sys.executable, "-c", "print('chopper-ok')"])
    sid = (await call(s, "start_session"))["data"]["session_id"]
    hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", "--config", str(APP_CONFIG)]))["data"]["window"]["hwnd"]
    target = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
    ref = pick(await call(s, "find_elements", target=target, keywords=["Customer name"]), "value")
    await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": ref}, value="replayed by chopper")
    await call(s, "browser_navigate", url=url)
    bref = pick(await call(s, "find_elements", target={"surface": "browser"}, keywords=["Name", "textbox"]), "type")
    await call(s, "browser_type", ref=bref, text="chopper")
    await call(s, "browser_close")
    await call(s, "end_session", session_id=sid)
    return await call(s, "record_stop")


async def main():
    serve("Name")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(RUN / "web"))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}/index.html"
    s = build_server()
    try:
        rec = await record(s, url, "probe-3surface")
        check("recorded 8 steps across 3 surfaces", rec["ok"] and rec["data"]["steps"] == 8)
        for i in range(3):
            t = time.monotonic()
            rp = await call(s, "replay", slug="probe-3surface")
            d = rp["data"]
            check(f"replay {i + 1} completed, 0 model calls, all steps ok ({time.monotonic() - t:.1f}s)",
                  rp["ok"] and d["state"] == "completed" and d["model_calls"] == 0 and all(x["ok"] for x in d["steps"])
                  and all(c["ok"] for c in d["cleanup"]))
        serve("Full name")  # the "app" changed: the recorded field is gone
        rp = await call(s, "replay", slug="probe-3surface")
        det = (rp.get("error") or {}).get("details") or {}
        check("broken page: replay stops at the browser_type step with REPLAY",
              not rp["ok"] and rp["error"]["code"] == "REPLAY" and det.get("failed_step") == "s006")
        check("failure bundle written", det.get("bundle") and Path(det["bundle"]).is_file())
        check("failed run cleaned up its session and browser", all(c["ok"] for c in det.get("cleanup", [])))
        check("no session left open", not (await call(s, "list_sessions"))["data"]["sessions"])
        rec2 = await record(s, url, "probe-3surface")
        check("re-recorded as version 2", rec2["ok"] and rec2["data"]["version"] == 2)
        check("version 2 replays on the changed page", (await call(s, "replay", slug="probe-3surface"))["ok"])
        rb = await call(s, "rollback_chop", slug="probe-3surface")
        check("rollback returns to version 1", rb["ok"] and rb["data"]["now_using_version"] == 1)
        chops = (await call(s, "list_chops"))["data"]["chops"]
        print(json.dumps(chops, indent=1))
    finally:
        for sess in (await call(s, "list_sessions"))["data"]["sessions"]:
            await call(s, "end_session", session_id=sess["session_id"])
        await call(s, "browser_close")
        httpd.shutdown()
    failed = [n for n, ok_ in CHECKS if not ok_]
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed; artifacts: {RUN}")
    sys.exit(1 if failed else 0)


asyncio.run(main())
