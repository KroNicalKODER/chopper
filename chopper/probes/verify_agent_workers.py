"""Background worker agents: start, queue (3 at a time), Agents panel, stop one, stop all, workers cannot start workers,
and a real worker CLI's MCP server gets the worker role. Mission Control subprocess with the stub agent (a reply takes
4 s), MCP tool layer in this process, a headless page on Mission Control. No model calls.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_agent_workers.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_agent_workers")
RUN.mkdir(parents=True)
PORT = 8801
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT),
                  CHOPPER_AGENT_STUB_DELAY_S="4", CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_HEADLESS="true",
                  CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))

from playwright.async_api import async_playwright  # noqa: E402

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.core import workers  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:200])
    return out


def states(ids):
    by = {w.id: w.state for w in workers.all_workers()}
    return [by.get(i) for i in ids]


async def until(cond, timeout=20):
    for _ in range(int(timeout / 0.25)):
        if cond():
            return True
        await asyncio.sleep(0.25)
    return False


async def main():
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        await asyncio.sleep(2)
        ids = [(await call(s, "start_worker", title=f"job {i}", task=f"apply to job {i}"))["data"]["worker_id"]
               for i in range(5)]
        ok = await until(lambda: states(ids).count("running") == 3)
        check(f"5 workers asked: 3 run at once, 2 queue ({states(ids)})", ok and states(ids).count("queued") == 2)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.click("#nav-agents")  # the Agents view on the rail
            await page.wait_for_function("document.querySelectorAll('#agentlist .agent').length === 5", timeout=10000)
            await page.screenshot(path=str(RUN / "agents_panel.png"))
            labels = await page.locator("#agentlist .agent .st").all_inner_texts()
            check(f"the Agents panel lists all 5 with their state ({labels})",
                  labels.count("running") == 3 and labels.count("queued") == 2)
            running = next(i for i, st in zip(ids, states(ids)) if st == "running")
            title = next(w.title for w in workers.all_workers() if w.id == running)
            await page.locator(f"#agentlist .agent:has(b:text-is('{title}')) button:text('Stop')").click()
            ok = await until(lambda: states([running]) == ["stopped"], 10)
            check(f"Stop on one running agent stops it ({title}); a queued one takes its place",
                  ok and await until(lambda: states(ids).count("queued") <= 1, 10))
            res = (await call(s, "wait_for_workers", timeout_s=60))["data"]["workers"]
            ok = await until(lambda: all(st in ("done", "stopped") for st in states(ids)), 60)
            done = [w for w in workers.all_workers() if w.id in ids and w.state == "done"]
            check(f"the others finish with their summary ({len(done)} done)",
                  ok and len(done) == 4 and all("stub agent received: Task (job" in w.result for w in done) and res)
            more = [(await call(s, "start_worker", title=f"extra {i}", task="x"))["data"]["worker_id"] for i in range(3)]
            await until(lambda: "running" in states(more), 10)
            await page.wait_for_selector("#stopall:not([hidden])", timeout=10000)
            await page.click("#stopall")
            ok = await until(lambda: all(st == "stopped" for st in states(more)), 10)
            check(f"Stop all stops every active agent ({states(more)})", ok)
            await b.close()

        # findings: kept word for word, also from a stopped worker; the last turn alone is not the result
        from chopper.agent import AgentEvent
        from chopper.viewer.workers import _said
        said = _said([AgentEvent(n=0, kind="text", text="ten prices"), AgentEvent(n=1, kind="done", text="ten prices"),
                      AgentEvent(n=2, kind="user", text="the user answered"), AgentEvent(n=3, kind="done", text="that is all")])
        os.environ.update({workers.ROLE_ENV: "worker", workers.ID_ENV: more[0]})
        from chopper.core.redaction.boundary import redact_value
        hidden = redact_value('Email asha.rao@example.com')
        w = build_server()
        saved = [await call(w, "save_finding", text=t) for t in ("Croma: 23499", hidden)]
        own = (await call(w, "read_findings"))["data"]["findings"]
        raw = [f.text for f in workers.findings(more[0])]
        for k in (workers.ROLE_ENV, workers.ID_ENV):
            os.environ.pop(k)
        got = next(x for x in (await call(s, "list_workers"))["data"]["workers"] if x["worker_id"] == more[0])
        again = next(x for x in (await call(s, "wait_for_workers", timeout_s=1))["data"]["workers"] if x["worker_id"] == more[0])
        check(f"a stopped worker's findings reach the main agent, once ({got['findings']}); its result keeps every turn's end ({said!r})",
              all(x["ok"] for x in saved) and got["state"] == "stopped" and len(got["findings"]) == 2 and "23499" in got["findings"][0]
              and "{{" in hidden and raw[1] == "Email asha.rao@example.com" and "asha" not in json.dumps([got, own]) and len(own) == 2 and own[0]["at"]
              and not again["findings"] and said == "ten prices\n\nthat is all")
        check("the main agent has no save_finding", "save_finding" not in [t.name for t in await s.list_tools()])

        os.environ[workers.ROLE_ENV] = "worker"
        out = await call(s, "start_worker", title="nested", task="x")
        os.environ.pop(workers.ROLE_ENV)
        check("a worker cannot start workers", not out["ok"] and out["error"]["code"] == "POLICY")

        # a worker whose process dies is started again once and told to go on from its findings; a finished one never is
        from chopper.viewer import workers as pool_file
        viewer.kill()  # its own pool works in the same folder and would take these too
        viewer.wait()

        class Dying:
            def __init__(self, *a, **k):
                self.told, self.log, self.usage, self.busy, self.asking = [], [], Usage(1.0), False, False
                made.append(self)

            def send(self, m):
                self.told.append(m)
                self.log = [AgentEvent(n=0, kind="text", text="half")] + ([AgentEvent(n=1, kind="error", text="exited", data={"crashed": True})]
                            if len(made) <= dies else [AgentEvent(n=1, kind="done", text="the rest")])

            def events(self, _):
                return self.log

            def stop(self):
                pass
        from chopper.agent.usage import Usage
        real, ends = pool_file.make_adapter, []
        pool_file.make_adapter, pool_file.surface.ensure_shared = Dying, lambda: None
        for dies in (1, 9):
            made, pool, w = [], pool_file.Pool(), workers.request("dies", "ten prices")
            for _ in range(8):
                pool.tick()
            ends.append((workers.get(w.id).state, len(made), ["read_findings" in m.told[0] for m in made]))
        pool_file.make_adapter = real
        check(f"a crashed worker is started again once and told to read its findings ({ends})",
              ends == [("done", 2, [False, True]), ("failed", 2, [False, True])])

        os.environ["CHOPPER_AGENT_ADAPTER"] = "agent-cli"
        from chopper.core.settings import agent_settings
        agent_settings.cache_clear()
        from chopper.agent.cli_agent import CliAgentAdapter
        from chopper.viewer.workers import WORKER_PROMPT
        ad = CliAgentAdapter(WORKER_PROMPT, env={workers.ROLE_ENV: "worker"})
        proc = ad._start()  # no message: no model call
        try:
            role = None
            for _ in range(40):
                time.sleep(0.5)
                for p in psutil.Process(proc.pid).children(recursive=True):
                    try:
                        if "chopper.mcp.server" in " ".join(p.cmdline()):
                            role = p.environ().get(workers.ROLE_ENV)
                    except psutil.Error:
                        pass
                if role:
                    break
            argv = " ".join(psutil.Process(proc.pid).cmdline())
            check(f"a real worker CLI: its MCP server runs with the worker role ({role}), worker prompt passed",
                  role == "worker" and "background worker agent" in argv)
        finally:
            ad._proc = proc
            ad.stop()
    finally:
        viewer.terminate()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
