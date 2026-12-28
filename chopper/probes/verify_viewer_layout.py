"""Mission Control layout and session cleanup, no model (stub agent). Viewer as a subprocess, MCP tool layer in process.

Screens: 3 hidden desktops show as equal tiles; clicking one makes it the big main view with the others as thumbnails;
clicking it again restores the grid. Chat: 25 stub messages scroll inside the chat pane, which stays at the newest one.
Cleanup: 4 test-app windows in one session close in one shared WM_CLOSE wait (worker_shutdown ok, under ~6 s).
`python -m chopper.testapp --canvas` opens the canvas-only layout.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_viewer_layout.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_viewer_layout")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_LOGS_DIR"] = str(RUN / "logs")  # own chats, frames and events: never the user's logs/chats
os.environ["CHOPPER_AGENT_ADAPTER"] = "stub"
os.environ["CHOPPER_VIEWER_PORT"] = PORT = "8795"

os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
from playwright.async_api import async_playwright  # noqa: E402

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.viewer.server import list_desktops  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def get(path):
    c = http.client.HTTPConnection("127.0.0.1", int(PORT), timeout=10)
    c.request("GET", path, headers={"Host": f"127.0.0.1:{PORT}"})
    return json.loads(c.getresponse().read())


async def call(s, name, **args):
    return json.loads((await s.call_tool(name, args)).content[0].text)


async def main():
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    sids = []
    for _ in range(80):  # desktops of an earlier probe would be counted as this one's
        if not list_desktops():
            break
        await asyncio.sleep(0.5)
    try:
        for _ in range(60):
            try:
                get("/api/desktops")
                break
            except OSError:
                await asyncio.sleep(0.25)
        for argv_extra in (["--canvas"], [], []):
            sid = (await call(s, "start_session"))["data"]["session_id"]
            sids.append(sid)
            out = await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", *argv_extra])
            if argv_extra:
                check("--canvas opens the canvas-only layout", out["data"]["window"]["title"] == "Chopper Canvas")
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1600, "height": 1000})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.wait_for_function("document.querySelectorAll('#grid .card').length >= 3", timeout=15000)
            await page.wait_for_timeout(2500)
            await page.screenshot(path=str(RUN / "1_grid.png"))
            others = await page.locator("#grid .card").count() - 1  # a screen the user has open is there too
            check("3 screens as equal tiles, none enlarged",
                  await page.locator("#grid .card.main").count() == 0 and not await page.locator("#grid.stage").count())
            await page.locator("#grid .card .screen").first.click()
            await page.wait_for_timeout(1500)
            main_box = await page.locator("#grid .card.main").bounding_box()
            thumb_boxes = [await t.bounding_box() for t in await page.locator("#grid .card.thumb").all()]
            await page.screenshot(path=str(RUN / "2_one_big.png"))
            check("click: one big main screen, the other 2 as a filmstrip under it",
                  main_box and len(thumb_boxes) == others and all(t["width"] < main_box["width"] / 2
                                                             and t["y"] > main_box["y"] + main_box["height"] - 5
                                                             for t in thumb_boxes))
            await page.locator("#grid .card.thumb .screen").first.click()
            await page.wait_for_timeout(800)
            check("click a thumbnail: it becomes the big one",
                  await page.locator("#grid .card.main").count() == 1 and await page.locator("#grid .card.thumb").count() == others)
            await page.locator("#grid .card.main .screen").click()
            await page.wait_for_timeout(800)
            check("click the big one again: back to equal tiles", await page.locator("#grid .card.main").count() == 0)

            for i in range(25):
                await page.fill("#chatin", f"message {i} " + "words " * 20)
                await page.press("#chatin", "Enter")
                await page.wait_for_timeout(150)
            await page.wait_for_timeout(2000)
            m = await page.evaluate("""() => { const c = document.getElementById('chatlog');
                return {sh: c.scrollHeight, ch: c.clientHeight, top: c.scrollTop}; }""")
            await page.screenshot(path=str(RUN / "3_chat.png"))
            check(f"chat scrolls inside its pane and shows the newest message ({m})",
                  m["sh"] > m["ch"] + 200 and m["sh"] - m["top"] - m["ch"] < 60)
            await b.close()

        t0 = time.perf_counter()
        for _ in range(3):
            await call(s, "launch_app", session_id=sids[1], argv=[sys.executable, "-m", "chopper.testapp"])
        t0 = time.perf_counter()
        end = await call(s, "end_session", session_id=sids[1])
        took = time.perf_counter() - t0
        steps = end["data"]["steps"]
        check(f"4 windows in one session closed in one wait: worker_shutdown ok, {took:.1f} s",
              steps["worker_shutdown"]["ok"] and steps["worker_shutdown"]["detail"]["closed"] == 4
              and all(w["ok"] for w in steps["worker_shutdown"]["detail"]["cleanup"]) and took < 8)
        sids.remove(sids[1])
    finally:
        for sid in sids:
            await call(s, "end_session", session_id=sid)
        viewer.terminate()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
