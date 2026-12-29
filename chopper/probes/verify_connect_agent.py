"""Connecting another agent: the texts the app shows are real settings, and an MCP client that is no AI program of ours
works with them, approvals in the app included. Also: which AI a chat starts with when the usual one is not installed.
No model. Run: .\\.venv\\Scripts\\python.exe probes\\verify_connect_agent.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from stand_in import start_file

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_connect_agent")
RUN.mkdir(parents=True)
PORT = 8837
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_VAULT_DB=str(RUN / "vault.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_TASKS_OPEN_VIEWER="false")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

CHECKS: list[bool] = []


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


def starts(path, adapter="agent-cli", **env):
    """start_with() and the first entry of the menu, on a PC where only what is on `path` is installed."""
    out = subprocess.run([sys.executable, "-c", "from chopper.agent import catalog as c; import json;"
                          "print(json.dumps([c.start_with(), c.available()[0]['installed']]))"], capture_output=True, text=True,
                         env={**os.environ, "PATH": str(path), "USERPROFILE": str(RUN), "CHOPPER_AGENT_ADAPTER": adapter, **env})
    return json.loads(out.stdout.splitlines()[-1]) if out.returncode == 0 else out.stderr[-300:]


async def main():
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    try:
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            ctx = await b.new_context(viewport={"width": 1500, "height": 950}, permissions=["clipboard-read", "clipboard-write"])
            page = await ctx.new_page()
            for _ in range(60):
                try:
                    await page.goto(f"http://127.0.0.1:{PORT}/")
                    break
                except Exception:
                    await asyncio.sleep(0.25)
            await page.click("#nav-agents")
            await page.click("#connect")
            await page.wait_for_selector("#connectpick option", state="attached")
            texts = {}
            for i in await page.locator("#connectpick option").evaluate_all("o=>o.map(x=>x.value)"):
                await page.select_option("#connectpick", i)
                await page.click("dialog.ask .row .btn.p")
                await page.wait_for_function("document.querySelector('dialog.ask .row .btn.p').textContent==='Copied'")
                texts[i] = (await page.evaluate("navigator.clipboard.readText()")).replace("\r\n", "\n")
                if i in ("claude-code", "codex"):
                    await page.screenshot(path=str(RUN / f"connect_{i}.png"))
            await page.keyboard.press("Escape")
            await page.wait_for_selector("dialog.ask", state="detached", timeout=5000)
            check(f"1 Copy gives each agent's text ({', '.join(texts)})", len(texts) == 7)

            entry = json.loads(texts["other"])["mcpServers"]["chopper"]
            codex = tomllib.loads(texts["codex"])["mcp_servers"]["chopper"]
            vs = json.loads(texts["vscode"])["servers"]["chopper"]
            same = all({k: e[k] for k in ("command", "args", "env")} == entry for e in (codex, vs))
            check("2 every text is valid and starts the same server; Codex may wait longer than the longest wait for the user",
                  same and Path(entry["command"]).exists() and codex["tool_timeout_sec"] > 600)

            # 3 a plain MCP client with nothing of this probe's environment but the copied settings (and no second app)
            env = {**entry["env"], "CHOPPER_TASKS_OPEN_VIEWER": "false", **({"PYTHONPATH": os.environ["PYTHONPATH"]} if "PYTHONPATH" in os.environ else {})}
            victim = RUN / "delete_me.txt"
            victim.write_text("x")
            t0 = time.monotonic()
            async with stdio_client(StdioServerParameters(command=entry["command"], args=entry["args"], env=env, cwd=str(RUN))) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    took = time.monotonic() - t0

                    async def call(name, **kw):
                        return json.loads((await s.call_tool(name, kw)).content[0].text)
                    packs = await call("list_packs")
                    ran = await call("run_command", argv=[sys.executable, "-c", "print('hello')"])
                    check(f"3 a plain MCP client works with the copied text (started in {took:.1f} s)", packs["ok"] and ran["ok"])
                    held = await call("run_command", argv=[*(["cmd", "/c", "del"] if sys.platform == "win32" else ["rm"]), str(victim)])
                    wait = asyncio.create_task(call("wait_for_user_tasks", timeout_s=30))
                    await page.click("#nav-tasks")
                    await page.locator("button:has-text('Approve'):visible").first.click(timeout=10000)
                    done = await wait
                    check("4 its risky command waits in the app; the user's Approve there runs it",
                          held["error"]["code"] == "APPROVAL" and done["data"]["tasks"][0]["state"] == "approved" and not victim.exists())
            await b.close()
    finally:
        viewer.terminate()
        viewer.wait(10)
    empty, tools = RUN / "empty", RUN / "tools"
    empty.mkdir()
    tools.mkdir()
    start_file(tools, "gemini")
    ext = {"PATHEXT": ".EXE;.CMD"}
    got = [starts(empty, **ext), starts(tools, **ext), starts(empty, "codex", **ext)]
    check(f"5 a chat starts with an AI that is installed; with none, the menu says the usual one is missing ({got})",
          got == [["agent-cli", False], ["gemini", False], ["codex", False]])
    print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return 0 if all(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
