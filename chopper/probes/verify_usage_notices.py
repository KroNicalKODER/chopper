"""B24: an agent's cost is shown per turn and in total, notices on the way, a pause at 50 % and 100 % asks the user.

The Chopper app as a subprocess on scratch DB and logs, the stub agent reporting $0.12 per turn on a $1 budget, a
headless page (no model calls). Also: the running total the real CLI reports is split into turns, across a restart.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_usage_notices.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_usage_notices")
RUN.mkdir(parents=True)
PORT = 8809
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_AGENT_STUB_COST_USD="0.12", CHOPPER_AGENT_CHAT_BUDGET_USD="1", CHOPPER_AGENT_WORKER_BUDGET_USD="0.2",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"),
                  CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium")
from playwright.async_api import async_playwright  # noqa: E402

from chopper.agent.cli_agent import CliAgentAdapter  # noqa: E402
from chopper.core import usertasks, workers  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402
from chopper.viewer.workers import Pool  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond, info=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


def chat():
    return api("GET", "/api/chat?chat=c1&since=0")


def kinds(kind):
    return [e for e in chat()["events"] if e["kind"] == kind]


async def say(text, n=1):
    for i in range(n):
        api("POST", "/api/chat", {"chat": "c1", "message": f"{text} {i}"})
        await asyncio.sleep(0.4)


async def until(cond, timeout=15):
    for _ in range(int(timeout / 0.25)):
        if v := cond():
            return v
        await asyncio.sleep(0.25)
    return None


def asks():
    return [t for t in api("GET", "/api/tasks")["tasks"] if "budget" in t["reason"]]


async def decide(decision):
    card = await until(asks)
    api("POST", "/api/tasks/decide", {"id": card[0]["id"], "decision": decision})
    await until(lambda: not asks())
    return card[0]


def turns_of_running_total():
    ad = CliAgentAdapter(budget=0)
    for total in (0.09, 0.14, 0.18):
        ad._handle({"type": "result", "total_cost_usd": total})
    ad._total_usd = 0.0  # what _start does: a new process counts from zero
    ad._handle({"type": "result", "total_cost_usd": 0.07})
    done = [e.data for e in ad.events(0)]
    return [round(d["turn_usd"], 2) for d in done], round(ad.usage.spent, 2), done[2]["cost_usd"]


async def worker_paused(decision):
    """A worker over 50 % is told something (a finished task): it waits for the user; the pool runs in this process."""
    pool, w = Pool(), workers.request("job", "apply")
    pool._start(w)
    pool.live[w.id].send("the user finished a task")
    pool.tick()
    at = workers.get(w.id)
    usertasks.decide(pool.live[w.id]._task, decision)
    await until(lambda: not pool.live[w.id].asking)
    pool.tick()
    return at, workers.get(w.id)


def start_viewer():
    return subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                            stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "a"))


async def main():
    turns, spent, total = turns_of_running_total()
    check("1 the CLI's running total becomes per-turn costs, also after a restart; the total is kept",
          turns == [0.09, 0.05, 0.04, 0.07] and spent == 0.25 and total == 0.18, f"{turns} {spent}")
    surface.ensure_shared = lambda: None  # no browser needed here
    at, end = await worker_paused("reject")
    _, went_on = await worker_paused("approve")
    check("10 a worker pauses at its own budget and shows its usage; Reject ends it, Approve lets it finish",
          at.state == "waiting_user" and "budget" in at.step and at.usage["percent"] == 60 and end.state == "failed"
          and "budget" in end.result and went_on.state == "done" and went_on.usage["spent"] == 0.24,
          f"{at.state}/{at.step}/{at.usage} -> {end.state}; {went_on.state} {went_on.usage}")
    viewer = start_viewer()
    try:
        await until(lambda: _up())
        await say("turn", 4)  # 12, 24, 36, 48 %
        notes = [e["data"].get("percent") for e in kinds("notice")]
        check("2 one notice per level passed (10, 20, 30, 40 %), no pause yet", notes == [12, 24, 36, 48] and not asks(),
              notes)
        await say("fifth")  # 60 %
        before = len(kinds("text"))
        await say("held")
        card = await until(asks)
        check("3 past 50 % the next message waits and a card asks", card and len(kinds("text")) == before
              and "60%" in card[0]["reason"] and chat()["usage"]["paused"], card and card[0]["reason"])
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.click("#nav-tasks")
            await page.wait_for_selector(f'.task[data-id="{card[0]["id"]}"]')
            await page.wait_for_function("document.querySelector('#agentusage').textContent.includes('used')")
            head = await page.inner_text(".ch:has(#agentusage)")
            done = await page.locator(".msg.done").last.inner_text()
            await page.screenshot(path=str(RUN / "usage_paused.png"))
            check("4 the page shows both this turn's cost and the total used, and the pause",
                  "this turn $0.12" in done and "total used $0.60" in done and "used $0.60 · 60%" in head and "paused" in head
                  and "held 0" in await page.locator(".msg.notice").last.inner_text(),
                  f"{done} | {head}")
            await page.locator(f'.task[data-id="{card[0]["id"]}"]').get_by_role("button", name="Approve").click()
            await until(lambda: len(kinds("text")) == before + 1)
            check("5 Approve in the page delivers the waiting message, once", len(kinds("text")) == before + 1
                  and kinds("text")[-1]["text"].endswith("held 0") and not chat()["usage"]["paused"])
            await page.click("#nav-board")
            rows = page.locator(".run.job")
            await page.wait_for_function("document.querySelector('#aicalls').textContent.includes('1.08')")
            first, foot = " ".join((await rows.first.inner_text()).split()), await page.inner_text("#aicalls")
            await page.screenshot(path=str(RUN / "board.png"))
            check("11 the run board lists what the agent did, with AI calls and cost; the bar at the bottom has the total, background agents included",
                  await rows.count() >= 6 and "held 0" in first and "$0.12" in first and "1 AI" in first and foot.startswith("AI calls 6 "), f"{first} | {foot}")
            await b.close()
        await say("more", 3)  # 72 % after the held turn, then 84, 96, 108 %
        await say("over")
        n = len(kinds("text"))
        card = await decide("reject")
        await say("after no")
        asked_again = await until(asks)
        check("6 100 % asks again; Reject drops the message and stays paused, the next message asks anew",
              "108%" in card["reason"] and len(kinds("text")) == n and kinds("error") and asked_again, card["reason"])
        await decide("approve")
        await until(lambda: len(kinds("text")) == n + 1)
        use = chat()["usage"]
        check("7 Approve past 100 % starts a new budget, the total goes on", use["percent"] == 12
              and use["spent"] == 1.2 and not use["paused"], use)
        saved = (RUN / "logs" / "chats" / "c1.jsonl").read_text(encoding="utf-8")
        viewer.kill()
        viewer.wait(10)
        viewer = start_viewer()
        await until(lambda: _up())
        check("8 usage survives a restart of the app", saved and chat()["usage"] == use, chat()["usage"])
        check("9 no task left open", not api("GET", "/api/tasks")["tasks"])
    finally:
        viewer.terminate()
    print(f"\n{sum(ok for _, ok in CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return all(ok for _, ok in CHECKS)


def _up():
    try:
        return chat()
    except (OSError, ValueError):
        return None


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
