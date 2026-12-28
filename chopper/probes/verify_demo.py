"""Rehearsal of the "Run, break, heal" video through Mission Control's own buttons, with the real hosted agent.

`python -m chopper.demo --no-open` in a scratch demo dir; headless Edge clicks: Run rows (4 green) -> Chaos -> Run rows (4
fail safely) -> Ask agent to repair (v2 verified, the batch's other failed runs closed) -> Run rows (4 green on v2, 0 AI
calls). Checks the demo DB at each stage and screenshots each stage. Costs agent usage.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_demo.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_demo")
RUN.mkdir(parents=True)
PORT = "8796"
DB = RUN / "demo" / "chopper.db"
CHECKS: list[tuple[str, bool]] = []

from playwright.async_api import async_playwright  # noqa: E402


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def get(path):
    conn = http.client.HTTPConnection("127.0.0.1", int(PORT), timeout=10)
    conn.request("GET", path, headers={"Host": f"127.0.0.1:{PORT}"})
    return json.loads(conn.getresponse().read())


def sql(query):
    with sqlite3.connect(DB) as db:
        return db.execute(query).fetchall()


def runs_since(t0):
    return sql(f"SELECT r.id, r.state, v.version, r.params FROM run r JOIN chop_version v ON v.id = r.chop_version_id "
               f"WHERE r.started_at >= '{t0}' ORDER BY r.started_at")


async def agent_turn(page, click, label):
    """Click a button that messages the agent; wait until its turn is done."""
    before = len([e for e in get("/api/chat")["events"] if e["kind"] in ("done", "error")])
    await click()
    for _ in range(200):
        await asyncio.sleep(3)
        chat = get("/api/chat")
        ends = [e for e in chat["events"] if e["kind"] in ("done", "error")]
        if len(ends) > before and not chat["busy"]:
            break
    end = ends[-1]
    tools = [e["tool"] for e in chat["events"] if e["kind"] == "tool_call"]
    print(f"-- {label}: {end['kind']} {end.get('data')} | tools so far {tools[-6:]} | {end.get('text', '')[:200]}")
    await page.wait_for_timeout(2500)
    await page.screenshot(path=str(RUN / f"{label}.png"))
    return end


def now():
    return sql("SELECT strftime('%Y-%m-%dT%H:%M:%f', 'now')")[0][0]


async def main():
    env = {**os.environ, "CHOPPER_DEMO_DIR": str(RUN / "demo"), "CHOPPER_VIEWER_PORT": PORT, "CHOPPER_VIEWER_LOCK": "false"}
    demo = subprocess.Popen([sys.executable, "-m", "chopper.demo", "--no-open"], env=env,
                            stdout=open(RUN / "demo_stdout.log", "w"), stderr=open(RUN / "demo_stderr.log", "w"))
    try:
        for _ in range(240):  # seeding records the Chop first
            try:
                if get("/api/demo").get("enabled"):
                    break
            except OSError:
                pass
            await asyncio.sleep(0.5)
        state = get("/api/demo")
        check("demo seeded: fresh DB with order-form v1, chaos off",
              state.get("enabled") and not state["chaos"] and sql("SELECT count(*) FROM chop_version")[0][0] == 1)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1600, "height": 1000})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.wait_for_selector("#demobar.on")

            t0 = now()
            end = await agent_turn(page, lambda: page.click("#runrows"), "1_run_rows")
            batch = runs_since(t0)
            check("1 Run rows: 4 runs completed on v1, one per customer",
                  end["ok"] and len(batch) == 4 and all(r[1] == "completed" and r[2] == 1 for r in batch)
                  and len({r[3] for r in batch}) == 4)

            await page.click("#chaos")
            await page.wait_for_timeout(1500)
            check("2 Chaos on (button and config)", get("/api/demo")["chaos"]
                  and await page.get_attribute("#chaos", "aria-pressed") == "true")

            t0 = now()
            await agent_turn(page, lambda: page.click("#runrows"), "3_broken")
            batch = runs_since(t0)
            check("3 after chaos: 4 runs stopped safely (failed or held)",
                  len(batch) == 4 and all(r[1] in ("failed", "waiting") for r in batch))

            t0 = now()
            end = await agent_turn(page, lambda: page.click("button.fix"), "4_healed")
            versions = sql("SELECT version, status, created_by FROM chop_version ORDER BY version")
            check("4 repair: v2 verified, created by repair", (2, "verified", "repair") in versions)
            check("4 repair: agent_assist row from agent-cli",
                  ("agent-cli",) in sql("SELECT agent FROM agent_assist"))
            check("4 repair: no failed run left held (desktops closed)",
                  not sql("SELECT id FROM run WHERE state IN ('waiting', 'running')"))

            t0 = now()
            end = await agent_turn(page, lambda: page.click("#runrows"), "5_autopilot")
            batch = runs_since(t0)
            check("5 Run rows on v2: 4 completed, 0 AI calls in those runs",
                  len(batch) == 4 and all(r[1] == "completed" and r[2] == 2 for r in batch)
                  and not sql(f"SELECT a.id FROM agent_assist a JOIN run r ON r.id = a.run_id WHERE r.started_at >= '{t0}'"))
            calls = [e for e in get("/api/chat")["events"] if e["kind"] == "tool_call"]
            lines = await page.locator("#chatlog .msg.tool").count()
            marked = await page.locator("#chatlog .msg.tool .r").count()
            check(f"chat pane: one line per tool call, each with its result mark ({len(calls)} calls)",
                  lines == len(calls) and marked == len(calls))
            await b.close()
    finally:
        conn = http.client.HTTPConnection("127.0.0.1", int(PORT), timeout=30)
        try:
            conn.request("POST", "/api/chat/stop", body="{}", headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1",
                                                                      "Content-Type": "application/json"})
            conn.getresponse().read()
        except OSError:
            pass
        demo.terminate()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
