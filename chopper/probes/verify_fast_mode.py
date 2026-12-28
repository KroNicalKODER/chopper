"""Fast / Careful for a chat: the choice in the page reaches the agent CLI. A stand-in CLI, no model calls.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_fast_mode.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_fast_mode")
RUN.mkdir(parents=True)
PORT = 8851
(RUN / "cli.py").write_text(f'''import json, sys
open(r"{RUN / "starts.jsonl"}", "a").write(json.dumps(sys.argv[1:]) + "\\n")
for line in sys.stdin:
    print(json.dumps({{"type": "system", "subtype": "init", "session_id": "s1"}}), flush=True)
    print(json.dumps({{"type": "result", "result": "", "total_cost_usd": 0.0, "num_turns": 1}}), flush=True)
''', encoding="utf-8")
(RUN / "cli.cmd").write_text(f'@"{sys.executable}" "{RUN / "cli.py"}" %*\n', encoding="utf-8")
os.environ.update(CHOPPER_VIEWER_LOCK="false", CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_AGENT_ADAPTER="agent-cli", CHOPPER_AGENT_CLI=str(RUN / "cli.cmd"),
                  CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")

from playwright.async_api import async_playwright  # noqa: E402

CHECKS = []


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def effort(n):
    """The effort the n-th started CLI was given; None = its own default."""
    end = time.monotonic() + 10
    while time.monotonic() < end:
        lines = (RUN / "starts.jsonl").read_text().splitlines() if (RUN / "starts.jsonl").exists() else []
        if len(lines) >= n:
            argv = json.loads(lines[n - 1])
            return argv[argv.index("--effort") + 1] if "--effort" in argv else None
        time.sleep(0.1)
    return "never started"


def start():
    p = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(), stdout=subprocess.DEVNULL,
                         stderr=open(RUN / "viewer_stderr.log", "a"))
    for _ in range(100):
        try:
            api("GET", "/api/chats")
            return p
        except OSError:
            time.sleep(0.1)
    raise SystemExit("the app did not start")


def stop(p):
    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    p.wait()


async def main():
    app = start()
    try:
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1400, "height": 850})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            mode, ai = page.get_by_label("How it works"), page.get_by_label("AI for this chat")
            await mode.wait_for()
            check("1 a chat starts on Careful", await mode.input_value() == "careful")
            await page.fill("#chatin", "hello")
            await page.press("#chatin", "Enter")
            check("2 Careful leaves the effort to the AI program", await asyncio.to_thread(effort, 1) is None)
            code, out = api("POST", "/api/chat/ai", {"chat": "c1", "mode": "fast"})
            check(f"3 a chat that has begun keeps its choice ({out.get('error')})", code == 409)

            await page.get_by_role("button", name="New chat").click()
            await mode.wait_for()
            await mode.select_option("fast")
            await page.wait_for_function("document.getElementById('agentstate').textContent.includes('Fast')")
            await page.screenshot(path=RUN / "fast.png")
            await ai.select_option("codex")
            await page.wait_for_function("[...document.querySelectorAll('#chatlog .ai')].some(l => l.hidden) && !document.getElementById('agentstate').textContent.includes('Fast')")
            hidden = not await mode.is_visible() and "Fast" not in await page.inner_text("#agentstate")
            check(f"4 another AI does not offer the choice ({await page.inner_text(chr(35) + 'agentstate')})", hidden)
            await ai.select_option("agent-cli")
            await mode.wait_for()
            check("5 a new chat can choose, also after looking at another AI", await mode.input_value() == "fast")
            await page.fill("#chatin", "hello")
            await page.press("#chatin", "Enter")
            check("6 Fast starts the AI program with low effort", await asyncio.to_thread(effort, 2) == "low")
            check("7 an unknown mode is refused", api("POST", "/api/chat/ai", {"chat": "c2", "mode": "x"})[0] == 409)
            await b.close()
        stop(app)
        app = start()
        modes = {c: api("GET", f"/api/chat?chat={c}&since=0")[1]["mode"] for c in ("c1", "c2")}
        api("POST", "/api/chat", {"chat": "c2", "message": "again"})
        check(f"8 after a restart of the app the chats keep it ({modes})",
              modes == {"c1": "careful", "c2": "fast"} and effort(3) == "low")
        api("POST", "/api/chat/close", {"chat": "c2"})
        new = api("POST", "/api/chat/new")[1]["chat"]
        check("9 closing the chat forgets it", new == "c2" and api("GET", "/api/chat?chat=c2&since=0")[1]["mode"] == "careful")
    finally:
        stop(app)
    print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return len(CHECKS) == 9 and all(CHECKS)


sys.exit(0 if asyncio.run(main()) else 1)
