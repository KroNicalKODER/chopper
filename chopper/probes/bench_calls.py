"""Where the time goes: a form on a hidden desktop and a local web page through the MCP tool layer, each call timed.
No checks; run it before and after a speed change.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_calls.py   (cwd = chopper/)
"""
import asyncio
import collections
import json
import os
import statistics
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_calls")
RUN.mkdir(parents=True)
os.environ.update({"CHOPPER_DB": str(RUN / "chopper.db"), "CHOPPER_VAULT_DB": str(RUN / "vault.db"), "CHOPPER_LOGS_DIR": str(RUN / "logs"),
                   "CHOPPER_REPAIR_HOLD_S": "0", "CHOPPER_GUARD_ENABLED": "false", "CHOPPER_SCREENS_HANDOVER": "false",
                   "CHOPPER_VIEWER_LOCK": "false", "CHOPPER_BROWSER_MODE": "chromium", "CHOPPER_BROWSER_HEADLESS": "true",
                   "CHOPPER_BROWSER_PERSISTENT": "false"})
T0 = time.perf_counter()
from chopper.mcp.server import build_server  # noqa: E402
from chopper.core.redaction import engine as red  # noqa: E402

IMPORT = time.perf_counter() - T0
PAGE = "<title>Orders</title><h1>Orders</h1>" + "".join(f"<label>{n}<input></label>" for n in (
    "Customer name", "City", "Amount", "Phone", "Note")) + "<button onclick=\"o.textContent='Saved'\">Save</button><p id=o>Ready</p>"
took: dict[str, list[float]] = collections.defaultdict(list)
masked: dict[str, list[float]] = collections.defaultdict(list)
_redact, inside = red.Redactor.redact, [0.0]


def timed_redact(self, text):
    t = time.perf_counter()
    try:
        return _redact(self, text)
    finally:
        inside[0] += time.perf_counter() - t


red.Redactor.redact = timed_redact


async def call(s, name, **args):
    t, inside[0] = time.perf_counter(), 0.0
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    took[name].append(time.perf_counter() - t)
    masked[name].append(inside[0])
    if not out["ok"]:
        print("!!", name, json.dumps(out["error"])[:300])
    return out


async def ref(s, target, word, action=None):
    found = await call(s, "find_elements", target=target, keywords=[word])
    return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if not action or action in m["actions"])


async def main():
    s = build_server()
    page = RUN / "page.html"
    page.write_text(PAGE, encoding="utf-8")
    import http.server
    import threading
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("H", (http.server.SimpleHTTPRequestHandler,), {
        "__init__": lambda self, *a: http.server.SimpleHTTPRequestHandler.__init__(self, *a, directory=str(RUN)),
        "log_message": lambda *a: None}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    t = time.perf_counter()
    await call(s, "list_sessions")
    print(f"import {IMPORT:.2f}s, first call {time.perf_counter() - t:.2f}s")
    await call(s, "record_start", slug="bench", title="bench")
    sid = (await call(s, "start_session"))["data"]["session_id"]
    try:
        hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp"]))["data"]["window"]["hwnd"]
        d = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
        for _ in range(3):
            for name, value in (("Customer name", "Test Customer"), ("City", "Springfield")):
                await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, d, name, "value")}, value=value)
        await call(s, "invoke", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, d, "Submit order")},
                   expect={"query": {"name": "Status: order submitted"}, "exists": True})
        b = {"surface": "browser"}
        await call(s, "browser_navigate", url=f"http://127.0.0.1:{srv.server_port}/page.html")
        for word in ("Customer name", "City", "Amount", "Phone", "Note"):
            await call(s, "browser_type", ref=await ref(s, b, word), text="Test")
        await call(s, "browser_click", ref=await ref(s, b, "Save"))
    finally:
        await call(s, "end_session", session_id=sid)
    await call(s, "browser_close")
    await call(s, "record_stop")
    runs = []
    for _ in range(3):
        t = time.perf_counter()
        out = await call(s, "replay", slug="bench")
        runs.append(time.perf_counter() - t)
        assert out["ok"], out["error"]
    for name, v in sorted(took.items(), key=lambda kv: -sum(kv[1])):
        print(f"{name:18} n={len(v):2} median {statistics.median(v) * 1000:7.0f} ms  first {v[0] * 1000:7.0f}  "
              f"masking {statistics.median(masked[name]) * 1000:6.0f} ms")
    print("replays", [f"{r:.2f}s" for r in runs])


asyncio.run(main())
