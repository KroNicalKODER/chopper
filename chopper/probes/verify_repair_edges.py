"""Edge cases of the held-run repair resume (D19), through the MCP tool layer. Each check states the expected
behaviour; a FAIL is a finding, not necessarily a bug.

1 inserted step at the failed position resumes   2 insert at the start falls back to a full replay
3 hold expiry on the next tool call             4 restart: orphaned runs failed, live servers' runs kept
5 holds are per run (browser runs share one page)    6 guard: value-only change (browser, desktop)
7 guard: another window in the held session      8 control: untouched run resumes
Uses a scratch DB under artifacts/, never data/chopper.db.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_repair_edges.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_repair_edges")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.core.settings import repair_settings  # noqa: E402
from chopper.mcp import server as mcp_server  # noqa: E402
from chopper.mcp import tools_chops  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402
from chopper.trajectory import replay as replayer  # noqa: E402
from chopper.testapp.__main__ import DEFAULT_CONFIG  # noqa: E402

APP_CONFIG = RUN / "form.json"  # the test app, not Notepad: Notepad restores earlier windows across runs (tasks.md)
APP_CONFIG.write_text(DEFAULT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")

PAGE = "<!doctype html><title>Chopper form</title><label>{label} <input aria-label='{label}'></label>"
CHECKS: list[tuple[str, bool]] = []
WEB, PAD = "edge-web", "edge-notepad"


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def serve(label):
    (RUN / "web").mkdir(exist_ok=True)
    (RUN / "web" / "index.html").write_text(PAGE.format(label=label), encoding="utf-8")


def sql(query, *args):
    db = sqlite3.connect(RUN / "chopper.db")
    try:
        return db.execute(query, args).fetchall()
    finally:
        db.close()


def set_owner(run_id, pid):
    db = sqlite3.connect(RUN / "chopper.db")
    db.execute("UPDATE run SET owner_pid=? WHERE id=?", (pid, run_id))
    db.commit()
    db.close()


def run_state(run_id):
    return sql("SELECT state FROM run WHERE id=?", run_id)[0][0]


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']}" + ("" if out["ok"] else f" {json.dumps(out['error'])[:400]}"))
    return out


def pick(found, action):
    return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if action in m["actions"])


def swap(request, keyword, path, extra=()):
    step = next(x for x in request["steps"] if x["step_key"] == request["failed_step"])
    inputs = json.loads(json.dumps(step["inputs"]))
    ref = inputs["query"]["ref"] if "query" in inputs else inputs["ref"]
    ref["$element"].update(keyword=keyword, path=path)
    return {"failed_step": request["failed_step"], "diagnosis": "element moved",
            "changes": [{"op": "replace", "step_key": request["failed_step"], "inputs": inputs}, *extra],
            "expected_effect": "re-find", "risk": "low", "approval_needed": False, "why_minimal": "locator only"}


async def fail(s, slug):
    """Replay the current version, which must fail; return (run_id, repair request)."""
    rp = await call(s, "replay", slug=slug)
    assert not rp["ok"], f"{slug} was expected to fail"
    run_id = rp["error"]["details"]["run_id"]
    return run_id, (await call(s, "repair_request", run_id=run_id))["data"]


async def web_fix(s, run_id, r, extra=(), **kw):
    return await call(s, "repair_apply", run_id=run_id, proposal=swap(r, "Full name", r["error"]["details"]
                                                                       ["candidates"][0], extra), **kw)


async def pad_fix(s, run_id, r, real, **kw):
    return await call(s, "repair_apply", run_id=run_id, proposal=swap(r, "Customer name", real), **kw)


async def back_to_v1(s, slug):
    while (await call(s, "rollback_chop", slug=slug))["data"]["now_using_version"] != 1:
        pass


async def record(s, url):
    await call(s, "record_start", slug=WEB, title="edge: browser form")
    await call(s, "browser_navigate", url=url)
    await call(s, "browser_type", ref=pick(await call(s, "find_elements", target={"surface": "browser"},
                                                      keywords=["Name"]), "type"), text="chopper")
    await call(s, "browser_close")
    await call(s, "record_stop")

    await call(s, "record_start", slug=PAD, title="edge: test app set_value")
    sid = (await call(s, "start_session"))["data"]["session_id"]
    hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", "--config", str(APP_CONFIG)]))["data"]["window"]["hwnd"]
    ref = pick(await call(s, "find_elements", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd},
                          keywords=["Customer name"]), "value")
    await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": ref}, value="edge case")
    await call(s, "end_session", session_id=sid)
    await call(s, "record_stop")
    # simulated app change: v1's element path no longer exists
    (step_id, raw), = sql("SELECT id, inputs FROM step WHERE action='set_value'")
    inputs = json.loads(raw)
    real = inputs["query"]["ref"]["$element"]["path"]
    inputs["query"]["ref"]["$element"]["path"] = real.rsplit(" > ", 1)[0] + " > Old editor"
    db = sqlite3.connect(RUN / "chopper.db")
    db.execute("UPDATE step SET inputs=? WHERE id=?", (json.dumps(inputs), step_id))
    db.commit()
    db.close()
    return real


async def main():
    serve("Name")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(RUN / "web"))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    s = mcp_server.build_server()
    try:
        real = await record(s, f"http://127.0.0.1:{httpd.server_port}/index.html")
        serve("Full name")

        # 1 insert at the failed position: the inserted step runs first, nothing earlier re-runs
        run_id, r = await fail(s, WEB)
        nav = next(x for x in r["steps"] if x["action"] == "browser_navigate")
        out = await web_fix(s, run_id, r, [{"op": "insert", "step_key": "s001", "action": "browser_navigate",
                                            "inputs": nav["inputs"]}])
        rep = (out.get("data") or {}).get("replay") or {}
        check("1 insert at the failed position resumes there: steps run = [s004, s002, s003]",
              out["ok"] and rep.get("resumed_from") == "s004"
              and [x["step_key"] for x in rep.get("steps", [])] == ["s004", "s002", "s003"])
        await back_to_v1(s, WEB)

        # 2 insert at the start touches the prefix: full replay (browser prefix is idempotent, so no approval)
        run_id, r = await fail(s, WEB)
        out = await web_fix(s, run_id, r, [{"op": "insert", "step_key": None, "action": "browser_navigate",
                                            "inputs": nav["inputs"]}])
        check("2 insert at the start falls back to a full replay",
              out["ok"] and out["data"]["replay"]["resumed_from"] is None)
        await back_to_v1(s, WEB)

        # 3 expiry is checked on every tool call: the first call after the deadline releases the run
        repair_settings().hold_s = 3
        run_id, r = await fail(s, PAD)
        await asyncio.sleep(5)
        open_after = len((await call(s, "list_sessions"))["data"]["sessions"])
        check(f"3a first tool call after the deadline released it: sessions open {open_after}, run {run_state(run_id)}",
              open_after == 0 and run_state(run_id) == "failed")
        out = await pad_fix(s, run_id, r, real)
        det = (out.get("error") or {}).get("details") or {}
        check("3b repair after expiry: blocked 'no longer held', full replay needs user_approved",
              det.get("resume_blocked") == "the failed run is no longer held open" and det.get("side_effects"))
        repair_settings().hold_s = 300

        # 4 restart: a new server marks runs of dead server processes failed, never those of live ones
        run_id, r = await fail(s, PAD)
        mcp_server._cleanup()
        replayer.HELD.clear()  # what a new process starts with
        dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
        live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        try:
            other_run, _ = await fail(s, WEB)  # held by "another server" that is still alive
            replayer.HELD.clear()
            set_owner(run_id, int(dead.stdout))
            set_owner(other_run, live.pid)
            tools_chops._open_store.cache_clear()  # a new server opens the store
            await call(s, "list_chops")
            check("4a run of a dead server marked failed on startup", run_state(run_id) == "failed")
            check("4b run of a live server left waiting", run_state(other_run) == "waiting")
        finally:
            live.kill()
            mcp_server._cleanup()
        tools_chops._open_store.cache_clear()
        await call(s, "list_chops")
        check("4c once that server is gone, its run is failed too", run_state(other_run) == "failed")

        # 5 holds are per run (B6): a browser and a desktop failure are held together; each browser run has its own window
        web_run, web_r = await fail(s, WEB)
        pad_run, pad_r = await fail(s, PAD)
        check("5a a browser and a desktop failure are held at the same time",
              run_state(web_run) == "waiting" and run_state(pad_run) == "waiting")
        out = await web_fix(s, web_run, web_r)
        check("5b repairing the browser run resumes it in place; the desktop run stays held",
              out["ok"] and out["data"]["replay"]["resumed_from"] is not None and run_state(pad_run) == "waiting")
        await back_to_v1(s, WEB)
        web_a, _ = await fail(s, WEB)
        web_b, _ = await fail(s, WEB)
        check("5c two browser failures are held together, each in its own window",
              run_state(web_a) == "waiting" and run_state(web_b) == "waiting")
        dropped = [await call(s, "cancel_replay", run_id=r) for r in (pad_run, web_a, web_b)]
        check("5d cancel_replay(run_id) drops a held run and ends its sessions",
              all(d["ok"] and d["data"]["released"] for d in dropped)
              and all(run_state(r) == "failed" for r in (pad_run, web_a, web_b)))

        # 6 value-only changes while held
        run_id, r = await fail(s, WEB)
        held_win = next(n for n in surface._WINDOWS if n.startswith("r"))  # the held run's own window
        ref = pick(await call(s, "find_elements", target={"surface": "browser", "window": held_win},
                              keywords=["Full name"]), "type")
        await call(s, "browser_type", ref=ref, text="intruder", window=held_win)
        out = await web_fix(s, run_id, r)
        check("6a browser value typed while held is noticed (full replay instead of resume; no approval, "
              "the browser prefix is idempotent)", out["ok"] and out["data"]["replay"]["resumed_from"] is None)
        await back_to_v1(s, WEB)

        run_id, r = await fail(s, PAD)
        t = r["bundle"]["target"]
        ref = pick(await call(s, "find_elements", target=t, keywords=["Customer name"]), "value")
        await call(s, "set_value", session_id=t["session_id"], hwnd=t["hwnd"], query={"ref": ref}, value="intruder")
        out = await pad_fix(s, run_id, r, real)
        det = (out.get("error") or {}).get("details") or {}
        check("6b form text set while held is noticed",
              det.get("resume_blocked") == "the screen changed while the run waited")

        # 7 another window in the held session
        run_id, r = await fail(s, PAD)
        await call(s, "launch_app", session_id=r["bundle"]["target"]["session_id"], argv=["charmap.exe"])
        out = await pad_fix(s, run_id, r, real)
        det = (out.get("error") or {}).get("details") or {}
        check("7 an extra window in the held session is noticed",
              det.get("resume_blocked") == "the screen changed while the run waited")

        # 8 control: nothing touched while held -> the desktop run resumes (the hash is stable)
        run_id, r = await fail(s, PAD)
        out = await pad_fix(s, run_id, r, real)
        check("8 untouched desktop run resumes at s003",
              out["ok"] and out["data"]["replay"]["resumed_from"] == "s003")
        check("no session left open", not (await call(s, "list_sessions"))["data"]["sessions"])
        check("no run left waiting or running",
              sql("SELECT count(*) FROM run WHERE state IN ('waiting', 'running')")[0][0] == 0)
    finally:
        for sess in (await call(s, "list_sessions"))["data"]["sessions"]:
            await call(s, "end_session", session_id=sess["session_id"])
        await call(s, "browser_close")
        httpd.shutdown()
    failed = [n for n, ok_ in CHECKS if not ok_]
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks as expected; artifacts: {RUN}")
    sys.exit(1 if failed else 0)


asyncio.run(main())
