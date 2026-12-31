"""B3: replay params, cancel mid-run. Through the MCP tool layer, scratch DB under artifacts/.

params: a browser Chop recorded with params={"msg": ...} types two different values in two replays (read back
from an echo element), refuses missing/unknown params, stores run.params. cancel: cancel_replay during a long
terminal step stops the run before the next step and ends its session. Approved steps: verify_approvals.py (B10).
Run: .\\.venv\\Scripts\\python.exe probes\\verify_replay_lifecycle.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_replay_lifecycle")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_REPAIR_HOLD_S"] = "0"

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402

PAGE = ("<!doctype html><title>Params probe</title><input aria-label='Message' "
        "oninput=\"document.getElementById('o').textContent = this.value\"><output id=o aria-label='Echo'></output>")
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:300])
    return out


async def find_ref(s, keyword):
    found = await call(s, "find_elements", target={"surface": "browser"}, keywords=[keyword])
    return found["data"]["results"][0]["matches"][0]["ref"]


def read_text(replayed):
    return next((x.get("text") for x in replayed["data"]["steps"] if x["action"] == "browser_read_text"), None)


async def params(s, url):
    await call(s, "record_start", slug="probe-params", title="probe: type a param", params={"msg": "first value"})
    await call(s, "browser_navigate", url=url)
    await call(s, "browser_type", ref=await find_ref(s, "Message"), text="first value")
    await call(s, "browser_read_text", ref=await find_ref(s, "Echo"))
    await call(s, "browser_close")
    rec = await call(s, "record_stop")
    check("recorded with param msg", rec["ok"] and rec["data"]["params"] == ["msg"] and not rec["data"]["unused_params"])
    out = await call(s, "replay", slug="probe-params")
    check("missing param refused, nothing run", not out["ok"] and out["error"]["details"]["missing"] == ["msg"])
    out = await call(s, "replay", slug="probe-params", params={"msg": "x", "bogus": "y"})
    check("unknown param refused", not out["ok"] and out["error"]["details"]["unknown"] == ["bogus"])
    for value in ("hello from run A", "second run, B"):
        out = await call(s, "replay", slug="probe-params", params={"msg": value})
        check(f"replay typed {value!r} (echo read back)", out["ok"] and out["data"]["state"] == "completed"
              and read_text(out) == value)
    with sqlite3.connect(RUN / "chopper.db") as db:
        stored = [json.loads(p) for (p,) in db.execute("SELECT params FROM run WHERE params IS NOT NULL")]
    check("run.params stored per run", stored[-2:] == [{"msg": "hello from run A"}, {"msg": "second run, B"}])

    (RUN / "web" / "index.html").write_text(PAGE.replace("'Message'", "'Your message'"), encoding="utf-8")
    failed = await call(s, "replay", slug="probe-params", params={"msg": "typed by the repair"})
    run_id = failed["error"]["details"]["run_id"]
    req = (await call(s, "repair_request", run_id=run_id))["data"]
    step = next(x for x in req["steps"] if x["step_key"] == req["failed_step"])
    inputs = json.loads(json.dumps(step["inputs"]))
    inputs["ref"]["$element"].update(keyword="Your message", path=req["error"]["details"]["candidates"][0])
    fixed = await call(s, "repair_apply", run_id=run_id, proposal={
        "failed_step": req["failed_step"], "diagnosis": "field renamed", "risk": "low", "approval_needed": False,
        "changes": [{"op": "replace", "step_key": req["failed_step"], "inputs": inputs}],
        "expected_effect": "types into the renamed field", "why_minimal": "only the locator changes"})
    check("full-replay repair reuses the failed run's params",
          fixed["ok"] and inputs["text"] == {"$param": "msg"} and read_text({"data": fixed["data"]["replay"]})
          == "typed by the repair")


async def cancel(s):
    marker, begun = RUN / "after_cancel.txt", RUN / "begun.txt"
    await call(s, "record_start", slug="probe-cancel", title="probe: cancel mid-run")
    sid = (await call(s, "start_session"))["data"]["session_id"]
    await call(s, "run_command", argv=[sys.executable, "-c", f"import time; open(r'{begun}', 'w').close(); time.sleep(4)"])
    await call(s, "run_command", argv=[sys.executable, "-c", f"open(r'{marker}', 'w').close()"])
    await call(s, "end_session", session_id=sid)
    await call(s, "record_stop")
    marker.unlink()
    begun.unlink()
    task = asyncio.create_task(call(s, "replay", slug="probe-cancel"))
    while not begun.exists() and not task.done():  # until it is inside the 4 s step
        await asyncio.sleep(0.05)
    await call(s, "cancel_replay")
    out = await task
    d = out["data"] if out["ok"] else {}
    check("cancel during a long step: state cancelled after that step",
          out["ok"] and d["state"] == "cancelled" and [x["step_key"] for x in d["steps"]] == ["s001", "s002"])
    check("cancelled run did not run the next step", not marker.exists())
    sessions = await call(s, "list_sessions")
    check("cancelled run ended its session", d and all(c["ok"] for c in d["cleanup"])
          and not sessions["data"].get("sessions"))


async def main():
    (RUN / "web").mkdir()
    (RUN / "web" / "index.html").write_text(PAGE, encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(RUN / "web"))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    s = build_server()
    try:
        await params(s, f"http://127.0.0.1:{httpd.server_port}/index.html")
        await cancel(s)
    finally:
        await call(s, "browser_close")
        httpd.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
