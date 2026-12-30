"""Other AIs in the chat (2026-12-25, agent/acp_agent.py): choosing one, signing in, Chopper's tools only, stop, resume.
No model and no account: probes/fake_ai/fake_acp.py plays the AI, started as OpenAI Codex would be.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_other_ais.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from stand_in import start_file

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_other_ais")
FAKE = RUN / "fake"
FAKE.mkdir(parents=True)
PORT = 8831
CMD = start_file(RUN, "codex-acp", Path(__file__).parent / "fake_ai" / "fake_acp.py")
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_TASKS_OPEN_VIEWER="false", FAKE_ACP_STATE=str(FAKE),
                  CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"), CHOPPER_AGENT_COMMANDS=json.dumps({"codex": str(CMD)}),
                  CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_AGENT_ID="codex")

import psutil  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

from chopper.core import workers  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=40)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def seen(key):
    f = FAKE / "seen.jsonl"
    rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []
    return [r for r in rows if key in r]


def state(chat="c1"):
    return api("GET", f"/api/chat?chat={chat}&since=0")[1]


async def until(cond, seconds=40.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := cond():
            return got
        await asyncio.sleep(0.1)
    return None


async def say(message, chat="c1"):
    """The events of this turn, once it is over."""
    n = len(state(chat)["events"])
    code, out = api("POST", "/api/chat", {"chat": chat, "message": message})
    if code != 200:
        return [{"kind": "refused", "text": out.get("error", "")}]
    await until(lambda: not state(chat)["busy"])
    return state(chat)["events"][n:]


def kinds(events, kind):
    return [e for e in events if e["kind"] == kind]


def app(log):
    return subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                            stdout=subprocess.DEVNULL, stderr=open(RUN / log, "w"))


async def up():
    def answers():
        try:
            return api("GET", "/api/ais")[0] == 200
        except OSError:
            return False
    await until(answers)


async def main():
    viewer = app("viewer.log")
    try:
        await up()
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            page.set_default_timeout(10000)
            await page.goto(f"http://127.0.0.1:{PORT}/")
            pick = page.locator("#chatlog .ai:first-of-type select")
            await pick.locator("option[value=kiro]").wait_for(state="attached")
            offered = await pick.locator("option").all_inner_texts()
            missing = next(a for a in api("GET", "/api/ais")[1]["ais"] if a["id"] == "kiro")
            code = 0
            if not missing["installed"]:
                await pick.select_option("kiro")
                await page.locator("#chatlog .note code").wait_for()
                await page.screenshot(path=str(RUN / "1_not_installed.png"))
                await until(lambda: state()["agent"] == "kiro")
                code, out = api("POST", "/api/chat", {"message": "hello"})
            check(f"1 the page lists the AIs; one that is not installed says how to get it, and a message to it is refused ({offered}, {code})",
                  len(offered) >= 3 and (missing["installed"] or code == 500 and "not installed" in out["error"]))
            await pick.select_option("codex")
            await until(lambda: state()["agent"] == "codex")
            await page.fill("#chatin", "hello")
            await page.keyboard.press("Enter")
            button = page.locator("#chatlog .msg.error button", has_text="Sign in")
            await button.wait_for()
            await page.screenshot(path=str(RUN / "2_sign_in.png"))
            await button.click()
            signed = await until(lambda: any("Signed in." in e["text"] for e in state()["events"]))
            check("2 not signed in: the chat says so, its Sign in button signs in", signed and (FAKE / "signed_in").exists())

            first = await say("my secret-free question")
            second = await say("and another")
            prompts = [p["prompt"] for p in seen("prompt")]
            check("3 answers come as one text; the instructions go with the first message only; the AI's own costs are counted",
                  kinds(first, "text")[0]["text"].startswith("fake AI received:") and len(kinds(first, "text")) == 1
                  and "hosted inside the Chopper app" in prompts[0] and prompts[1] == "and another"
                  and kinds(second, "done")[0]["data"]["turn_usd"] == 0.02 and state()["usage"]["spent"] == 0.04)

            used = await say("use chopper")
            env = seen("server_env")[-1]["server_env"]
            check(f"4 it calls Chopper's real MCP server; the chat shows the tool and its result ({env['CHOPPER_AGENT_ID']})",
                  [e["tool"] for e in kinds(used, "tool_call")] == ["check_command_policy"] and kinds(used, "tool_result")[0]["ok"]
                  and env["CHOPPER_AGENT_ID"] == "codex" and env["CHOPPER_REDACT_KNOWN_TERMS_FILE"] == str(RUN / "terms.txt"))
            await say("ask shell")
            await say("other server")
            given = {p["tool"]: p["permission"].get("optionId") for p in seen("permission")}
            check(f"5 Chopper's tool is allowed once; a shell command that calls itself Chopper's and another MCP server are refused ({given})",
                  given == {"chopper": "yes", "shell": "no", "other server": "no"})

            start = seen("started")[-1]
            cfg, can = json.loads(start["codex"]), seen("capabilities")[-1]["capabilities"]
            check("6 it was started read-only, with its own home, its other tools and its telemetry off, and no file or terminal access",
                  start["mode"] == "read-only" and Path(start["home"]).parts[-2:] == ("agent", "codex")
                  and not cfg["features"]["shell_tool"] and not cfg["analytics"]["enabled"] and cfg["web_search"] == "disabled"
                  and not can["terminal"] and not any(can["fs"].values()))

            gone = []
            for text in ("run shell now", "long shell"):
                pid = seen("started")[-1]["pid"]
                out = await say(text)
                gone.append(any("tool of its own" in e["text"] for e in out) and out[-1]["kind"] == "error"
                            and bool(await until(lambda: not psutil.pid_exists(pid), 5)))
                again = await say("still there?")
            check("7 an AI that runs a tool of its own without asking is stopped, finished or still running; the next message starts it again",
                  gone == [True, True] and not seen("survived") and kinds(again, "text"))
            check("8 started again it goes on with the same conversation, whose old answers are not shown twice",
                  len({x["loaded"] for x in seen("loaded")}) == 1 and "OLD ANSWER" not in json.dumps(state()["events"])
                  and any("goes on with this conversation" in e["text"] for e in again))

            api("POST", "/api/chat", {"message": "wait for me"})
            await asyncio.sleep(1)
            pid = seen("started")[-1]["pid"]
            t = time.monotonic()
            api("POST", "/api/chat/stop", {})
            took = time.monotonic() - t
            await until(lambda: not state()["busy"])
            check(f"9 Stop ends it ({took:.1f} s)", not psutil.pid_exists(pid) and not state()["busy"])
            late, _ = api("POST", "/api/chat/ai", {"chat": "c1", "ai": "agent-cli"})
            await page.screenshot(path=str(RUN / "3_chat.png"))
            await page.locator("#chattabs > button").click()
            await until(lambda: len(api("GET", "/api/chats")[1]["chats"]) == 2)
            check("10 a chat that has begun keeps its AI; a new chat starts with the AI chosen last",
                  late == 409 and state("c2")["agent"] == "codex")
            await b.close()

        w = workers.request("part", "use chopper in the background")
        done = await until(lambda: (x := workers.get(w.id)) and x.state in workers.FINAL and x)
        env = seen("server_env")[-1]["server_env"]
        check(f"11 a background worker runs on the AI that asked for it, as a worker ({done and done.state}, {done and done.result!r})",
              done and done.state == "done" and "Chopper answered" in done.result and env["CHOPPER_AGENT_ROLE"] == "worker")

        before = len(seen("started"))
        w = workers.request("prices", "ten prices")
        done = await until(lambda: (x := workers.get(w.id)) and x.state in workers.FINAL and x, 120)
        check(f"11b its program dies halfway: a new one reads what was found and finishes ({done and done.state}, {done and done.restarts} restart)",
              done and done.state == "done" and done.restarts == 1 and "Croma: 23499" in done.result and len(seen("started")) == before + 2)

        viewer.terminate()
        viewer.wait(10)
        viewer = app("viewer2.log")
        await up()
        before = len(seen("started"))
        back = await say("after the restart")
        check("12 after the app restarts the chat is still with its AI and goes on",
              state()["agent"] == "codex" and kinds(back, "text") and len(seen("started")) == before + 1
              and seen("loaded")[-1]["loaded"] == seen("loaded")[0]["loaded"])
        api("POST", "/api/chat/stop", {})
        api("POST", "/api/chat/close", {"chat": "c1"})
        check("13 a closed chat leaves nothing behind", not list((RUN / "logs" / "chats").glob("c1.*")))
    finally:
        viewer.terminate()
    left = [r["pid"] for r in seen("started") if psutil.pid_exists(r["pid"])
            and "fake_acp" in " ".join(psutil.Process(r["pid"]).cmdline())]
    check(f"14 no AI process is left ({left})", not left)
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
