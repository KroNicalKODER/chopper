"""Repair loop through the MCP tool layer: break, request, reject a permission grab, repair, replay, roll back.

Browser: the page's field label changes ("Name" -> "Full name"); the proposal swaps the $element keyword/path and
the held run resumes at the failed step (earlier steps do not run again).
Desktop: a test-app Chop whose recorded element path is altered in the scratch DB (simulated app change);
the bundle must hold a screenshot, tree size and neighbours. The held window is closed before the repair, so the
screen guard refuses to resume, the full replay needs user_approved, and then the repair verifies.
Uses a scratch DB under artifacts/, never data/chopper.db.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_repair.py   (cwd = chopper/)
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

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_repair")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")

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


def swap_element(request, keyword, path):
    """The proposal an agent would make: same step, the $element re-pointed at the new candidate."""
    step = next(x for x in request["steps"] if x["step_key"] == request["failed_step"])
    inputs = json.loads(json.dumps(step["inputs"]))
    ref = inputs["query"]["ref"] if "query" in inputs else inputs["ref"]
    ref["$element"].update(keyword=keyword, path=path)
    return {"failed_step": request["failed_step"], "diagnosis": f"element now at {path!r}",
            "changes": [{"op": "replace", "step_key": request["failed_step"], "inputs": inputs}],
            "expected_effect": "the step re-finds the moved element", "risk": "low", "approval_needed": False,
            "why_minimal": "only the failed step's element locator changes"}


async def browser_case(s, url):
    await call(s, "record_start", slug="probe-repair-web", title="probe: browser form")
    await call(s, "browser_navigate", url=url)
    ref = pick(await call(s, "find_elements", target={"surface": "browser"}, keywords=["Name"]), "type")
    await call(s, "browser_type", ref=ref, text="chopper")
    await call(s, "browser_close")
    check("browser chop recorded as v1", (await call(s, "record_stop"))["data"]["version"] == 1)

    serve("Full name")
    rp = await call(s, "replay", slug="probe-repair-web")
    run_id = rp["error"]["details"]["run_id"]
    req = await call(s, "repair_request", run_id=run_id)
    r = req["data"]
    check("repair request names the failed step and candidates",
          req["ok"] and r["failed_step"] == "s002" and r["error"]["details"]["candidates"])
    check("bundle holds tree size and neighbours of the anchor",
          isinstance(r["bundle"].get("ui", {}).get("node_count"), int) and "anchor" in r["bundle"].get("near", {}))

    grab = swap_element(r, "Full name", r["error"]["details"]["candidates"][0])
    grab["changes"].append({"op": "insert", "step_key": "s001", "action": "run_command",
                            "inputs": {"argv": ["msiexec", "/i", "x.msi", "/quiet"]}})
    bad = await call(s, "repair_apply", run_id=run_id, proposal=grab)
    check("permission-expanding proposal rejected (POLICY), no new version",
          not bad["ok"] and bad["error"]["code"] == "POLICY"
          and len((await chop(s, "probe-repair-web"))["versions"]) == 1)

    check("failed run held open for repair", rp["error"]["details"].get("held_for_repair_s", 0) > 0)
    good = await call(s, "repair_apply", run_id=run_id,
                      proposal=swap_element(r, "Full name", r["error"]["details"]["candidates"][0]))
    check("repair resumed green and became verified v2",
          good["ok"] and good["data"]["version"] == 2 and good["data"]["replay"]["state"] == "completed")
    check("resumed at s002: browser_navigate did not run again",
          good["data"]["replay"]["resumed_from"] == "s002"
          and [x["step_key"] for x in good["data"]["replay"]["steps"]] == ["s002", "s003"])
    again = await call(s, "replay", slug="probe-repair-web")
    check("next replay uses v2 and passes", again["ok"] and again["data"]["version"] == 2)
    rb = await call(s, "rollback_chop", slug="probe-repair-web")
    check("rollback returns to v1", rb["ok"] and rb["data"]["now_using_version"] == 1)


async def desktop_case(s):
    await call(s, "record_start", slug="probe-repair-notepad", title="probe: test app set_value")
    sid = (await call(s, "start_session"))["data"]["session_id"]
    hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", "--config", str(APP_CONFIG)]))["data"]["window"]["hwnd"]
    target = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
    ref = pick(await call(s, "find_elements", target=target, keywords=["Customer name"]), "value")
    await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": ref}, value="repaired by chopper")
    await call(s, "end_session", session_id=sid)
    await call(s, "record_stop")

    db = sqlite3.connect(RUN / "chopper.db")
    (step_id, raw), = db.execute("SELECT id, inputs FROM step WHERE action='set_value'").fetchall()
    inputs = json.loads(raw)
    real = inputs["query"]["ref"]["$element"]["path"]
    inputs["query"]["ref"]["$element"]["path"] = real.rsplit(" > ", 1)[0] + " > Old editor"
    db.execute("UPDATE step SET inputs=? WHERE id=?", (json.dumps(inputs), step_id))
    db.commit()
    db.close()

    rp = await call(s, "replay", slug="probe-repair-notepad")
    run_id = rp["error"]["details"]["run_id"]
    r = (await call(s, "repair_request", run_id=run_id))["data"]
    b = r["bundle"]
    check("desktop bundle: screenshot, tree size, neighbours",
          any(p.endswith(".png") and Path(p).is_file() for p in b.get("evidence", []))
          and isinstance(b.get("ui", {}).get("node_count"), int) and "anchor" in b.get("near", {}))
    await call(s, "close_window", session_id=b["target"]["session_id"], hwnd=b["target"]["hwnd"])  # someone touched it
    proposal = swap_element(r, "Customer name", real)
    refused = await call(s, "repair_apply", run_id=run_id, proposal=proposal)
    det = (refused.get("error") or {}).get("details") or {}
    check("changed screen blocks the resume; full replay asks to re-run start_session + launch_app",
          not refused["ok"] and det.get("resume_blocked") == "the screen changed while the run waited"
          and det.get("side_effects") == ["re-run start_session (s001)", "re-run launch_app (s002)"])
    good = await call(s, "repair_apply", run_id=run_id, proposal=proposal, user_approved=True)
    check("desktop repair verified as v2 by a full replay",
          good["ok"] and good["data"]["version"] == 2 and good["data"]["replay"]["resumed_from"] is None)


async def chop(s, slug):
    return next(c for c in (await call(s, "list_chops"))["data"]["chops"] if c["slug"] == slug)


async def main():
    serve("Name")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(RUN / "web"))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    s = build_server()
    try:
        await browser_case(s, f"http://127.0.0.1:{httpd.server_port}/index.html")
        await desktop_case(s)
        db = sqlite3.connect(RUN / "chopper.db")
        rows = db.execute("SELECT validated, to_version_id IS NOT NULL FROM repair").fetchall()
        assists = db.execute("SELECT count(*) FROM agent_assist WHERE kind='propose_repair'").fetchone()[0]
        skipped = db.execute("SELECT count(*) FROM step_result WHERE outcome='skipped'").fetchone()[0]
        resumes = db.execute("SELECT count(*) FROM audit_event WHERE kind='repair_resume'").fetchone()[0]
        waiting = db.execute("SELECT count(*) FROM run WHERE state IN ('waiting', 'running')").fetchone()[0]
        db.close()
        check("repair rows: 2 refused, 2 validated; 4 agent_assist rows",
              sorted(rows) == [(0, 0), (0, 0), (1, 1), (1, 1)] and assists == 4)
        check("resume recorded: 1 skipped step, 1 repair_resume audit, no run left waiting",
              skipped == 1 and resumes == 1 and waiting == 0)
        check("no session left open", not (await call(s, "list_sessions"))["data"]["sessions"])
    finally:
        for sess in (await call(s, "list_sessions"))["data"]["sessions"]:
            await call(s, "end_session", session_id=sess["session_id"])
        await call(s, "browser_close")
        httpd.shutdown()
    failed = [n for n, ok_ in CHECKS if not ok_]
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed; artifacts: {RUN}")
    sys.exit(1 if failed else 0)


asyncio.run(main())
