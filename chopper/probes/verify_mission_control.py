"""B7: Mission Control (the viewer) during a live replay. Scratch DB, real MCP tool layer, viewer as a subprocess.

A Chop over the test app (hidden desktop), a local page (browser) and a 4 s terminal step is recorded and replayed;
mid-run the viewer must report the run as running with some steps done, the desktop and the browser as live screens,
and a screenshot of the page is taken. Then chaos breaks the app, a scripted repair resumes the held run as v2, and the viewer shows the
version tree v1 -> v2 and 1 AI call on the failed run. Screenshots land in this run's artifacts.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_mission_control.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_mission_control")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_LOGS_DIR"] = str(RUN / "logs")  # own chats, frames and events: never the user's logs/chats
os.environ.setdefault("CHOPPER_VIEWER_PORT", "8799")
PORT = int(os.environ["CHOPPER_VIEWER_PORT"])
VIEWER = f"http://127.0.0.1:{PORT}"

os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
from playwright.async_api import async_playwright  # noqa: E402

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.testapp.__main__ import DEFAULT_CONFIG  # noqa: E402

CONFIG = RUN / "form.json"
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(path):
    with urllib.request.urlopen(VIEWER + path, timeout=10) as r:
        return json.loads(r.read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:300])
    return out


async def ref(s, target, keyword, action=None):
    found = await call(s, "find_elements", target=target, keywords=[keyword])
    return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if not action or action in m["actions"])


async def record(s, url):
    await call(s, "record_start", slug="mission-demo", title="probe: desktop + browser + terminal")
    sid = (await call(s, "start_session"))["data"]["session_id"]
    hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", "--config",
                                                              str(CONFIG)]))["data"]["window"]["hwnd"]
    t = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
    await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, t, "Customer name", "value")},
               value="Mission Control")
    await call(s, "browser_navigate", url=url)
    await call(s, "run_command", argv=[sys.executable, "-c", "import time; print('working...'); time.sleep(4)"])
    await call(s, "post_stroke", session_id=sid, hwnd=hwnd, query={"ref": await ref(s, t, "Pane")},
               points=[[20, 160], [120, 30], [220, 160], [320, 30], [420, 160]])
    await call(s, "browser_close")
    await call(s, "end_session", session_id=sid)
    return await call(s, "record_stop")


async def shoot(page, name):
    await page.reload()
    await page.wait_for_timeout(2500)  # streams and polls fill in
    path = RUN / f"{name}.png"
    await page.screenshot(path=str(path))
    return path


async def run(s, url, page):
    rec = await record(s, url)
    check("recorded 8 steps", rec["ok"] and rec["data"]["steps"] == 8)
    task = asyncio.create_task(call(s, "replay", slug="mission-demo"))
    mid = None
    for _ in range(40):  # wait until the replay is inside the terminal step
        await asyncio.sleep(0.5)
        runs = api("/api/runs")["runs"]
        if runs and runs[0]["state"] == "running" and sum(1 for x in runs[0]["steps"] if x["outcome"]) >= 4:
            mid = runs[0]
            break
    browser_live, desktops = api("/api/browser"), api("/api/desktops")["desktops"]
    print("mid-run screens:", browser_live, desktops)
    shot = await shoot(page, "mission_control_mid_run")
    check("mid-run: viewer shows the run as running with steps ticking",
          mid is not None and 4 <= sum(1 for x in mid["steps"] if x["outcome"]) < 8 and mid["ai_calls"] == 0)
    check("mid-run: browser and hidden desktop are live screens", bool(browser_live["windows"]) and len(desktops) >= 1)
    check("mid-run: page screenshot written", shot.stat().st_size > 20000)
    out = await task
    check("replay green", out["ok"] and out["data"]["state"] == "completed")
    done = api("/api/runs")["runs"][0]
    check("after: all 8 ticks passed, AI calls 0", done["state"] == "completed" and
          all(x["outcome"] == "passed" for x in done["steps"]) and done["ai_calls"] == 0)
    for _ in range(14):  # removed on close, or stale within CHOPPER_VIEWER_BROWSER_STALE_S if the viewer held it
        if not bool(api("/api/browser")["windows"]):
            break
        await asyncio.sleep(0.5)
    check("after: browser screen gone after close", not bool(api("/api/browser")["windows"]))

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    cfg["chaos"] = True
    CONFIG.write_text(json.dumps(cfg), encoding="utf-8")
    failed = await call(s, "replay", slug="mission-demo")
    run_id = failed["error"]["details"]["run_id"]
    req = (await call(s, "repair_request", run_id=run_id))["data"]
    step = next(x for x in req["steps"] if x["step_key"] == req["failed_step"])
    inputs = json.loads(json.dumps(step["inputs"]))
    inputs["query"]["ref"]["$element"].update(keyword="Full name", path=req["error"]["details"]["candidates"][0])
    fixed = await call(s, "repair_apply", run_id=run_id, proposal={
        "failed_step": req["failed_step"], "diagnosis": "field renamed to Full name", "risk": "low",
        "approval_needed": False, "changes": [{"op": "replace", "step_key": req["failed_step"], "inputs": inputs}],
        "expected_effect": "types into the renamed field", "why_minimal": "only the locator changes"})
    check("repair made v2 verified", fixed["ok"] and fixed["data"]["version"] == 2)
    chops = {c["slug"]: c for c in api("/api/chops")["chops"]}
    vers = chops["mission-demo"]["versions"]
    check("viewer version tree: v1 recorder -> v2 repair from v1",
          [(v["version"], v["created_by"], v["parent"]) for v in vers] == [(1, "recorder", None), (2, "repair", 1)])
    runs = {r["run_id"]: r for r in api("/api/runs")["runs"]}
    check("viewer: failed run shows 1 AI call, its step ticks show the failure",
          runs[run_id]["ai_calls"] == 1 and any(x["outcome"] == "failed" for x in runs[run_id]["steps"]))
    await shoot(page, "mission_control_after_repair")


async def main():
    CONFIG.write_text(DEFAULT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    (RUN / "web").mkdir()
    (RUN / "web" / "index.html").write_text(
        "<!doctype html><title>Order lookup</title><body style='font:24px system-ui;padding:40px;background:#eef'>"
        "<h1>Order lookup</h1><p>Chopper's browser is on this page.</p></body>", encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(RUN / "web")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        for _ in range(40):
            try:
                api("/api/desktops")
                break
            except OSError:
                await asyncio.sleep(0.25)
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="msedge")
            page = await b.new_page(viewport={"width": 1600, "height": 1000})
            await page.goto(VIEWER)
            await run(s, f"http://127.0.0.1:{httpd.server_port}/index.html", page)
            await b.close()
    finally:
        for sess in (await call(s, "list_sessions"))["data"].get("sessions") or []:
            await call(s, "end_session", session_id=sess["session_id"])
        await call(s, "browser_close")
        viewer.terminate()
        httpd.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
