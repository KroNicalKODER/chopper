"""Task packs: built-in packs load, open_pack gives sources first and tightens the guard, and a scratch pack's flow runs
a recorded browser Chop per item with typed questions (cached on the second run), stops at a broken Chop and retries.
Through the MCP tool layer, scratch DB, packs folder and answer cache under artifacts/.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_packs.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_packs")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_LOGS_DIR"] = str(RUN / "logs")
os.environ["CHOPPER_PACKS_DIRS"] = json.dumps([str(RUN / "packs")])
os.environ["CHOPPER_PACKS_ANSWERS_DIR"] = str(RUN / "answers")
os.environ["CHOPPER_REPAIR_HOLD_S"] = "0"
os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium")
os.environ["CHOPPER_GUARD_ENABLED"] = "false"
os.environ["CHOPPER_TASKS_OPEN_VIEWER"] = "false"  # winget install becomes an approve task (B10); never left to the user
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")
from chopper.core import guard  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.packs import engine  # noqa: E402

PAGE = ("<!doctype html><title>Pack probe</title><input aria-label='Message' "
        "oninput=\"document.getElementById('o').textContent = this.value\"><output id=o aria-label='Echo'></output>")
PACK = """
name: probe-greet
title: Probe greetings
description: types each name and asks for a greeting line per name
inputs:
  prefix: {description: "text before each name", default: "Hi"}
sources: [{name: local page, url: "http://127.0.0.1/"}]
approve_words: ["proceed"]
flow:
  - ask: {id: names, question: "Which names?", want: {names: list}}
  - foreach: "{answers.names.names}"
    as: who
    do:
      - chop: probe-echo
        params: {msg: "{inputs.prefix} {who}"}
      - ask: {id: greet, question: "A greeting line for this person", give: {name: "{who}"}, want: {line: str}}
"""
PACK_WHEN = """
name: probe-when
title: Probe branching
description: asks a follow-up only for the name the page echoes as Bob
sources: [{name: local page, url: "http://127.0.0.1/"}]
flow:
  - ask: {id: names, question: "Which names?", want: {names: list}}
  - foreach: "{answers.names.names}"
    as: who
    do:
      - chop: probe-echo
        params: {msg: "{who}"}
      - when: {value: "{last.text}", equals: "Bob"}
        do:
          - ask: {id: special, question: "A line for Bob", give: {name: "{who}"}, want: {line: str}, cache: false}
"""
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


async def call(s, tool, /, **args):
    out = json.loads((await s.call_tool(tool, args)).content[0].text)
    print(f"== {tool} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:300])
    return out


async def find_ref(s, keyword):
    found = await call(s, "find_elements", target={"surface": "browser"}, keywords=[keyword])
    return found["data"]["results"][0]["matches"][0]["ref"]


def runs_in_db():
    import sqlite3
    with sqlite3.connect(RUN / "chopper.db") as db:
        return db.execute("SELECT count(*) FROM run").fetchone()[0]


def echoes(view):
    return [o["text"] for r in view["results"] for o in r["outputs"]]


async def main(s, url):
    listed = (await call(s, "list_packs"))["data"]["packs"]
    names = {p["name"] for p in listed}
    check(f"built-in packs and the scratch packs listed ({sorted(names)})",
          {"job-apply", "shopping", "draw", "onboarding", "probe-greet", "probe-when"} <= names)
    jobs = (await call(s, "open_pack", name="job-apply"))["data"]
    check("open_pack job-apply: sources in order (LinkedIn first), tools and playbook",
          jobs["sources"][0]["name"] == "LinkedIn Jobs" and "read_profile" in jobs["tools"]["prefer"] and jobs["playbook"])
    onb = (await call(s, "open_pack", name="onboarding"))["data"]
    check("open_pack onboarding: company catalog first, installs guarded",
          onb["sources"][0]["name"] == "Company catalog" and guard.risky_word("Install") == "install")
    looked = await call(s, "run_command", argv=["winget", "list", "--id", "Git.Git", "--disable-interactivity"], timeout=60)
    refused = await call(s, "run_command", argv=["winget", "install", "--id", "Git.Git", "--exact"])
    check(f"read-only winget list runs without approval, winget install waits for approval (list: {looked['ok']}, {looked['resolved_by']})",
          looked["resolved_by"] == "subprocess_exit_code" and refused["error"]["code"] == "APPROVAL")
    check("before open_pack the scratch word is not guarded", guard.risky_word("Proceed") is None)
    opened = (await call(s, "open_pack", name="probe-greet"))["data"]
    check("open_pack lists the flow's missing Chop and cannot run yet",
          opened["missing_chops"] == ["probe-echo"] and not opened["can_run_flow"])
    check("open_pack adds the pack's approve_words to the guard", guard.risky_word("Proceed") == "proceed")

    await call(s, "record_start", slug="probe-echo", title="probe: echo a message", params={"msg": "first value"})
    await call(s, "browser_navigate", url=url)
    await call(s, "browser_type", ref=await find_ref(s, "Message"), text="first value")
    await call(s, "browser_read_text", ref=await find_ref(s, "Echo"))
    await call(s, "browser_close")
    await call(s, "record_stop")

    bad = await call(s, "run_pack", name="probe-greet", inputs={"bogus": "x"})
    check("unknown input refused", not bad["ok"] and "bogus" in bad["error"]["message"])
    nf = await call(s, "run_pack", name="job-apply", inputs={"role": "x"})
    check("a pack without a flow says to follow its playbook", not nf["ok"] and "no flow" in nf["error"]["message"])

    v = (await call(s, "run_pack", name="probe-greet"))["data"]
    check("run pauses at the first typed question", v["state"] == "waiting" and v["pause"]["id"] == "names")
    wrong = await call(s, "continue_pack", run_id=v["run_id"], answer={"names": "Ann"})
    check("an answer of the wrong type is refused, run still waiting", not wrong["ok"] and "wrong type" in
          wrong["error"]["message"])
    v = (await call(s, "continue_pack", run_id=v["run_id"], answer={"names": ["Ann", "Bob"]}))["data"]
    check("after the list, the first Chop ran and the per-item question shows only that item",
          v["state"] == "waiting" and v["pause"]["give"] == {"name": "Ann"} and echoes(v) == ["Hi Ann"])
    v = (await call(s, "continue_pack", run_id=v["run_id"], answer={"line": "hello Ann"}))["data"]
    v = (await call(s, "continue_pack", run_id=v["run_id"], answer={"line": "hello Bob"}))["data"]
    check(f"flow done: one replay per name, 3 questions ({echoes(v)})",
          v["state"] == "done" and echoes(v) == ["Hi Ann", "Hi Bob"] and v["questions_asked"] == 3)

    again = (await call(s, "run_pack", name="probe-greet", inputs={"prefix": "Hello"}))["data"]
    check("second run: every answer from the cache, 0 questions, new input used",
          again["state"] == "done" and again["questions_asked"] == 0 and echoes(again) == ["Hello Ann", "Hello Bob"])

    (RUN / "web" / "index.html").write_text(PAGE.replace("'Message'", "'Your message'"), encoding="utf-8")
    f = (await call(s, "run_pack", name="probe-greet"))["data"]
    check("a broken Chop pauses the flow as failed with the replay error",
          f["state"] == "failed" and f["pause"]["chop"] == "probe-echo" and f["pause"]["error"]["code"] == "REPLAY")
    (RUN / "web" / "index.html").write_text(PAGE, encoding="utf-8")  # stands in for a repair
    r = (await call(s, "continue_pack", run_id=f["run_id"], action="retry"))["data"]
    check("retry after the fix completes the flow", r["state"] == "done" and echoes(r) == ["Hi Ann", "Hi Bob"])
    (RUN / "web" / "index.html").write_text(PAGE.replace("'Message'", "'Your message'"), encoding="utf-8")
    f = (await call(s, "run_pack", name="probe-greet"))["data"]
    st = (await call(s, "continue_pack", run_id=f["run_id"], action="stop"))["data"]
    check("stop at a failed Chop ends the run", st["state"] == "stopped")
    (RUN / "web" / "index.html").write_text(PAGE, encoding="utf-8")
    # when: the follow-up is asked only where the page echoed "Bob"
    w = (await call(s, "run_pack", name="probe-when"))["data"]
    w = (await call(s, "continue_pack", run_id=w["run_id"], answer={"names": ["Ann", "Bob", "Cy"]}))["data"]
    check("when: the branch runs only for the item whose Chop read 'Bob'",
          w["state"] == "waiting" and w["pause"]["give"] == {"name": "Bob"} and echoes(w) == ["Ann", "Bob"])
    w = (await call(s, "continue_pack", run_id=w["run_id"], answer={"line": "hey Bob"}))["data"]
    check("when: flow done, Cy skipped the branch (2 questions)", w["state"] == "done"
          and echoes(w) == ["Ann", "Bob", "Cy"] and w["questions_asked"] == 2)

    # restart: a paused run is rebuilt from its journal; finished Chops are not run again
    w = (await call(s, "run_pack", name="probe-when"))["data"]  # names cached -> Ann, Bob replayed, pause at Bob
    runs_before = runs_in_db()
    engine.RUNS.clear()  # what a server restart loses
    w2 = (await call(s, "continue_pack", run_id=w["run_id"], answer={"line": "after restart"}))["data"]
    check(f"restart while waiting: the answer continues the run, finished Chops not re-run "
          f"({runs_in_db() - runs_before} new replays, 1 expected for Cy)",
          w2["state"] == "done" and echoes(w2) == ["Ann", "Bob", "Cy"] and runs_in_db() - runs_before == 1)
    (RUN / "web" / "index.html").write_text(PAGE.replace("'Message'", "'Your message'"), encoding="utf-8")
    f = (await call(s, "run_pack", name="probe-greet"))["data"]
    engine.RUNS.clear()
    (RUN / "web" / "index.html").write_text(PAGE, encoding="utf-8")
    r = (await call(s, "continue_pack", run_id=f["run_id"], action="retry"))["data"]
    check("restart at a failed Chop: retry rebuilds the run and completes it",
          f["state"] == "failed" and r["state"] == "done" and echoes(r) == ["Hi Ann", "Hi Bob"])
    gone = await call(s, "continue_pack", run_id="pack_0000000000", action="retry")
    check("an unknown run id is refused", not gone["ok"] and gone["error"]["code"] == "NOT_FOUND")

    cache = json.loads((RUN / "answers" / "probe-greet" / "answers.json").read_text(encoding="utf-8"))
    check(f"answer cache holds 3 answers under the run folder ({len(cache)})", len(cache) == 3)
    check("pack runs are journaled under the run's logs", len(list((RUN / "logs" / "packs").glob("pack_*.json"))) >= 6)


async def run():
    web = RUN / "web"
    web.mkdir()
    (web / "index.html").write_text(PAGE, encoding="utf-8")
    (RUN / "packs" / "probe-greet").mkdir(parents=True)
    (RUN / "packs" / "probe-greet" / "pack.yaml").write_text(PACK, encoding="utf-8")
    (RUN / "packs" / "probe-when").mkdir()
    (RUN / "packs" / "probe-when" / "pack.yaml").write_text(PACK_WHEN, encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(web))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    s = build_server()
    try:
        await main(s, f"http://127.0.0.1:{httpd.server_port}/index.html")
    finally:
        await call(s, "browser_close")
        httpd.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=1), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(run()) else 1)
