"""The Chopper app's lock: only a browser the app opened may use its page, and an Approve counts only if the app says the user
clicked it. The app runs as `python -m chopper` with the lock on; a stand-in for the user's browser records what it is told to
open. MCP tool layer in process, stub agent, no model. Run: .\\.venv\\Scripts\\python.exe probes\\verify_app_lock.py (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_app_lock")
RUN.mkdir(parents=True)
PORT, KEY_S = 8809, 8
OPENED = RUN / "opened.txt"
(RUN / "browser.py").write_text(f"import sys\nopen({str(OPENED)!r}, 'a').write(sys.argv[1] + '\\n')\n")
os.environ.update(CHOPPER_VIEWER_LOCK="true", CHOPPER_VIEWER_LOCK_KEY_S=str(KEY_S), CHOPPER_VIEWER_PORT=str(PORT),
                  CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_VAULT_DB=str(RUN / "vault.db"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_HEADLESS="true", CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_REDACT_LAYERS="light",
                  BROWSER=f'"{Path(sys.executable).as_posix()}" "{(RUN / "browser.py").as_posix()}" %s')
from playwright.async_api import async_playwright  # noqa: E402

from chopper.core import usertasks  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond, note=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}{f' ({note})' if note else ''}", flush=True)


def ask(method, path, body=None, **headers):
    """Another program on this computer."""
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
    c.request(method, path, json.dumps(body or {}) if method == "POST" else None,
              {"X-Chopper": "1", "Content-Type": "application/json", **headers})
    r = c.getresponse()
    return r.status, "" if r.status == 200 and path.startswith(("/stream", "/api/events")) else r.read().decode("utf-8", "replace")


async def until(cond, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if got := cond():
                return got
        except OSError:
            pass
        await asyncio.sleep(0.2)
    return None


def urls():
    return OPENED.read_text().split() if OPENED.exists() else []


def start():
    return subprocess.Popen([sys.executable, "-m", "chopper"], env=os.environ.copy(), stdout=subprocess.DEVNULL,
                            stderr=open(RUN / "app_stderr.log", "a"))


async def call(s, name, **args):
    return json.loads((await s.call_tool(name, args)).content[0].text)


async def main():
    app, s, sid = start(), build_server(), None
    try:
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            mine = await b.new_context(viewport={"width": 1400, "height": 900})
            page = await mine.new_page()
            first = (await until(urls))[0]
            await page.goto(first)
            await page.wait_for_function("told.readyState===1", timeout=10000)
            check("1 the browser Chopper opened gets the page; the key is gone from the address",
                  "?key=" in first and page.url == f"http://127.0.0.1:{PORT}/")

            shut = {p: ask("GET", p)[0] for p in ("/", "/api/tasks", "/api/chat", "/api/events", "/api/vault", "/api/screens",
                                                  "/browser.jpg?w=1_x", "/stream?desktop=Chopper_x")}
            shut |= {p: ask("POST", p, {"id": "x", "decision": "approve"})[0] for p in
                     ("/api/tasks/decide", "/api/chat", "/api/teach", "/api/vault/set", "/api/pictures/remove")}
            shut["wrong cookie"] = ask("GET", "/api/tasks", Cookie=f"chopper_{PORT}=guess")[0]
            shut["bad cookie"] = ask("GET", "/api/tasks", Cookie="a=\"; ;=,\x7f")[0]
            check("2 another program is refused everywhere", set(shut.values()) == {403}, shut)

            other = await (await b.new_context()).new_page()
            await other.goto(first)
            await other.screenshot(path=str(RUN / "locked.png"))
            check("3 a used key opens nothing, the page says what to do",
                  await other.get_by_role("button", name="Open Chopper").count() == 1 and await other.locator("#grid").count() == 0)

            n = len(urls())
            status, text = ask("POST", "/api/open")
            second = (await until(lambda: urls()[n:]))[0]
            check("4 a program may ask the app to open its page, but gets no key",
                  status == 200 and "key" not in text and second != first)
            await asyncio.sleep(KEY_S + 1)
            await other.goto(second)
            check("5 an unused key ends after a while", await other.locator("#grid").count() == 0)
            n = len(urls())
            again = await asyncio.to_thread(subprocess.run, [sys.executable, "-m", "chopper"], env=os.environ.copy(),
                                            capture_output=True, text=True, timeout=30)
            third = (await until(lambda: urls()[n:]))[0]
            await other.goto(third)
            check("6 starting Chopper again opens the running one", await other.locator("#grid").count() == 1
                  and "key" not in again.stdout + again.stderr)

            victim = RUN / "victim.txt"
            victim.write_text("x")
            held = await call(s, "run_command", argv=["cmd", "/c", "del", str(victim)])
            tid = held["error"]["details"]["task_id"]
            forged = usertasks.TASK_DIR / f"{tid}.decision.json"
            forged.write_text(json.dumps({"id": tid, "decision": "approve"}))
            await until(lambda: not forged.exists(), 10)
            await asyncio.sleep(1)
            check("7 a forged Approve file is thrown away, nothing runs", not forged.exists() and victim.exists()
                  and usertasks.get(tid).state not in usertasks.FINAL, usertasks.get(tid).state)
            await page.locator(".rail button, nav button").filter(has_text="Tasks").first.click()
            await page.locator(f'.task[data-id="{tid}"]').get_by_role("button", name="Approve").click()
            await until(lambda: usertasks.get(tid).state in usertasks.FINAL, 15)
            check("8 the user's own click works", usertasks.get(tid).state == "approved" and not victim.exists())

            out = await call(s, "run_command", argv=["curl", "-s", f"http://127.0.0.1:{PORT}/api/tasks"])
            check("9 an agent's command to the app's address waits for the user", not out["ok"] and out["error"]["code"] == "APPROVAL")

            sid = (await call(s, "start_session"))["data"]["session_id"]
            await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp"])
            try:
                await page.wait_for_function("[...document.querySelectorAll('#grid .card .screen img')].some(i=>i.naturalWidth>200)", timeout=20000)
                live = True
            except Exception:
                live = False
            check("10 live desktops still show", live)

            app.terminate()
            app.wait(10)
            ports = [p for p in urls()]
            app = start()
            fresh = (await until(lambda: urls()[len(ports):], 30))[0]
            await page.locator("#offline", has_text="restarted").wait_for(timeout=20000)
            tab = await mine.new_page()
            await tab.goto(fresh)
            await page.reload()
            check("11 after a restart the old tab says so and works once Chopper opened its new one", await page.locator("#grid").count() == 1)
            await b.close()
        log = (RUN / "app_stderr.log").read_text()
        check("12 nothing went wrong in the app, no key in its log", "Traceback" not in log and "key=" not in log)
    finally:
        if sid:
            await call(s, "end_session", session_id=sid)
        app.terminate()
    ok = sum(c for _, c in CHECKS)
    print(f"\n{ok}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    sys.exit(0 if ok == len(CHECKS) else 1)


if __name__ == "__main__":
    asyncio.run(main())
