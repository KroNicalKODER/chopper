"""B6: parallel replays. Through the MCP tool layer, scratch DB, Mission Control (viewer) as a subprocess.

4 test-app Chops on 4 hidden desktops: sequential vs replay_many (timing, sessions really overlapping, Mission Control
showing them running together + screenshot). One test-app form Chop x4 with different param values in parallel (bulk entry). Per-run cancel: one
run cancelled, its neighbour completes. Two browser Chops at once: the second is refused. Clean cleanup.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_parallel_runs.py   (cwd = chopper/)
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

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_parallel_runs")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_LOGS_DIR"] = str(RUN / "logs")  # own chats, frames and events: never the user's logs/chats
os.environ["CHOPPER_REPAIR_HOLD_S"] = "0"
os.environ["CHOPPER_VIEWER_PORT"] = PORT = os.environ.get("CHOPPER_VIEWER_PORT", "8797")

os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
from playwright.async_api import async_playwright  # noqa: E402

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.testapp.__main__ import DEFAULT_CONFIG  # noqa: E402
from chopper.trajectory import replay as replayer  # noqa: E402

N = 4
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=10) as r:
        return json.loads(r.read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:220])
    return out


async def record_app(s, slug, config, text, params=None):
    """One form row in Chopper's test app (a process per launch, no shared state; Notepad hands windows across
    hidden desktops and restores old tabs, see tasks.md)."""
    await call(s, "record_start", slug=slug, title=f"probe: form {slug}", **({"params": params} if params else {}))
    sid = (await call(s, "start_session"))["data"]["session_id"]
    hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", "--config",
                                                              str(config)]))["data"]["window"]["hwnd"]
    t = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
    found = await call(s, "find_elements", target=t, keywords=["Customer name"])
    ref = next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if "value" in m["actions"])
    await call(s, "set_value", session_id=sid, hwnd=hwnd, query={"ref": ref}, value=text)
    await call(s, "run_command", argv=[sys.executable, "-c", "import time; time.sleep(6)"])  # visible work per run
    await call(s, "end_session", session_id=sid)
    return await call(s, "record_stop")


async def record_web(s, url):
    await call(s, "record_start", slug="web-1", title="probe: browser")
    await call(s, "browser_navigate", url=url)
    await call(s, "run_command", argv=[sys.executable, "-c", "import time; time.sleep(3)"])
    await call(s, "browser_close")
    await call(s, "record_stop")


async def watch_sessions(s, stop: asyncio.Event, seen: list[int]):
    while not stop.is_set():
        seen.append(len((await call(s, "list_sessions"))["data"]["sessions"]))
        await asyncio.sleep(0.3)


def testapps():
    return {p.pid for p in psutil.process_iter(["cmdline"]) if "chopper.testapp" in " ".join(p.info["cmdline"] or [])}


async def run(s, page, url):
    before = testapps()
    config = RUN / "form.json"
    config.write_text(DEFAULT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    for i in range(N):
        rec = await record_app(s, f"app-{i + 1}", config, f"parallel run {i + 1}")
        assert rec["ok"], rec
    rec = await record_app(s, "form-param", config, "example value", params={"name": "example value"})
    check("form Chop recorded with param 'name'", rec["ok"] and rec["data"]["params"] == ["name"])
    await record_web(s, url)

    t0 = time.perf_counter()
    seq = [await call(s, "replay", slug=f"app-{i + 1}") for i in range(N)]
    seq_s = time.perf_counter() - t0
    check(f"sequential: {N} replays green ({seq_s:.1f} s)", all(r["ok"] for r in seq))

    stop, seen = asyncio.Event(), []
    watcher = asyncio.create_task(watch_sessions(s, stop, seen))
    many = asyncio.create_task(call(s, "replay_many", runs=[{"slug": f"app-{i + 1}"} for i in range(N)]))
    mid, link_ok = None, False
    for _ in range(40):
        await asyncio.sleep(0.5)
        running = [r for r in api("/api/runs")["runs"] if r["state"] == "running"]
        if len(running) == N and all(sum(1 for x in r["steps"] if x["outcome"]) >= 3 for r in running):
            mid = running
            await page.wait_for_timeout(2000)  # the open page picks up the new desktops on its next poll
            await page.screenshot(path=str(RUN / "mission_control_4_parallel.png"))
            r0 = running[0]
            d0 = ((r0.get("screens") or {}).get("desktops") or [""])[0]
            try:  # the page adds a desktop card on its next screens poll (every 2.5 s); fast runs can beat it
                await page.wait_for_function("d => [...document.querySelectorAll('.card .wins')].some(e => "
                                             "e.textContent.includes(d))", arg=d0, timeout=6000)
            except Exception:
                pass
            await page.locator(".run", has_text="#" + r0["run_id"][-4:]).first.click()
            await page.wait_for_timeout(1200)
            linked = await page.eval_on_selector_all(".card.linked .wins", "els => els.map(e => e.textContent)")
            runlinks = await page.eval_on_selector_all(".card .rl:not([hidden])", "els => els.length")
            await page.screenshot(path=str(RUN / "mission_control_run_linked.png"))
            link_ok = (len((r0.get("screens") or {}).get("desktops") or []) == 1 and len(linked) == 1
                       and r0["screens"]["desktops"][0] in linked[0] and runlinks >= N)
            break
    out = await many
    stop.set()
    await watcher
    d = out["data"]
    check(f"replay_many: {N} Chops green in {d['wall_s']} s vs {seq_s:.1f} s sequential",
          out["ok"] and d["all_ok"] and d["wall_s"] < seq_s * 0.75)
    check(f"sessions overlapped (max {max(seen)} hidden desktops at once)", max(seen) >= N)
    check(f"Mission Control showed {N} runs running at once (screenshot)", mid is not None)
    check("opening a run strip outlines exactly its own desktop; every screen names its run", link_ok)

    values = [f"bulk row {i}" for i in range(N)]
    bulk = await call(s, "replay_many", runs=[{"slug": "form-param", "params": {"name": v}} for v in values])
    check("same Chop x4 with different params in parallel, all green (set_value read back each value)",
          bulk["ok"] and bulk["data"]["all_ok"] and len({r["run_id"] for r in bulk["data"]["runs"]}) == N)

    pair = asyncio.create_task(call(s, "replay_many", runs=[{"slug": "app-1"}, {"slug": "app-2"}]))
    for _ in range(40):  # cancel one run once both are running
        await asyncio.sleep(0.25)
        if len(replayer.RUNNING) == 2:
            break
    victim = next(iter(replayer.RUNNING))
    await call(s, "cancel_replay", run_id=victim)
    res = {r["run_id"]: r for r in (await pair)["data"]["runs"]}
    check("per-run cancel: the cancelled run stops, its neighbour completes",
          res[victim]["state"] == "cancelled" and [r["state"] for k, r in res.items() if k != victim] == ["completed"])

    two = await call(s, "replay_many", runs=[{"slug": "web-1"}, {"slug": "web-1"}])
    states = sorted((r["ok"], (r["error"] or {}).get("code")) for r in two["data"]["runs"])
    check("two browser Chops at once: both run, each in its own window", states == [(True, None), (True, None)])

    check("no session left open", not (await call(s, "list_sessions"))["data"]["sessions"])
    check("no test app left behind", not (testapps() - before))


async def main():
    (RUN / "web").mkdir()
    (RUN / "web" / "index.html").write_text("<!doctype html><title>p</title><p>browser chop</p>", encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(RUN / "web")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        for _ in range(60):
            try:
                api("/api/desktops")
                break
            except OSError:
                await asyncio.sleep(0.25)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1600, "height": 1000})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await run(s, page, f"http://127.0.0.1:{httpd.server_port}/index.html")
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
