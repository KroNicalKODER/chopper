"""The contract between the steps of a Chop (DB.md D45): a command gets its data by name, hands its result back by name, and runs
side by side only after Chopper has proven it. No browser, no AI, scratch DB. Through the MCP tool layer.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_step_contract.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_step_contract")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_PROFILE_FILES_DIR=str(RUN / "files"),
                  CHOPPER_REPAIR_HOLD_S="0", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_REPLAY_MAX_PARALLEL="4")
from chopper.mcp.server import build_server  # noqa: E402
from chopper.mcp.tools_chops import _store  # noqa: E402
from chopper.trajectory.record import make_step, save_steps  # noqa: E402

SHOP = RUN / "shop.py"  # stands for the page: the price of a product, with signs a wrong encoding would break
SHOP.write_text("import sys\nprint(sys.argv[1], '\\u20b9', len(sys.argv[1]) * 100, '\\u2713')\n", encoding="utf-8")
TIMES = "import time,sys,json,glob,os\nfrom pathlib import Path\nt=time.time(); time.sleep(.7)\n"
LOG = f"open(r'{RUN / 'times.txt'}','a').write(f'{{t}} {{time.time()}}\\n')\n"
GOOD = RUN / "good.py"  # keeps the contract; writes its file into the run's folder
GOOD.write_text(TIMES + "page=json.load(sys.stdin)['page']\nPath(sys.argv[1],'out.txt').write_text(page,encoding='utf-8')\nprint('found:',page.strip())\n" + LOG, encoding="utf-8")
GUESS = RUN / "guess.py"  # takes the newest saved file, whatever it was given
GUESS.write_text(TIMES + f"f=max(glob.glob(r'{RUN / 'files'}\\*.txt' if os.name=='nt' else r'{RUN / 'files'}/*.txt'),key=os.path.getmtime)\n"
                 "print('found:',open(f,encoding='utf-8').read().strip())\n" + LOG, encoding="utf-8")
NAMES = ["Radio", "Headphones", "Keyboard mini", "Mouse"]
CHECKS: list[bool] = []


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


async def call(s, tool, **args):
    out = json.loads((await s.call_tool(tool, args)).content[0].text)
    print(f"  {tool} ok={out['ok']}" + ("" if out["ok"] else f" {out['error']['message'][:200]}"), flush=True)
    return out


def most_at_once():
    f = RUN / "times.txt"
    spans = [tuple(map(float, line.split())) for line in f.read_text().splitlines()] if f.exists() else []
    f.unlink(missing_ok=True)
    return max((sum(a <= t < b for a, b in spans) for t, _ in spans), default=0)


async def rows(s, slug):
    most_at_once()
    out = (await call(s, "replay_many", runs=[{"slug": slug, "params": {"product": n}} for n in NAMES]))["data"]
    return out


def right(out, key="result"):
    return out["all_ok"] and all(r["copied"][key]["text"].strip() == f"found: {n} ₹ {len(n) * 100} ✓" for r, n in zip(out["runs"], NAMES))


async def record(s, slug, script, **more):
    await call(s, "record_start", slug=slug, title=slug, params={"product": "Lamp"})
    await call(s, "run_command", argv=[sys.executable, str(SHOP), "Lamp"], keep_as="page")
    if script is GUESS:
        await call(s, "save_text", name="page", text="{{copied:page}}")
    await call(s, "run_command", argv=[sys.executable, str(script), "{{run:folder}}"], data={"page": "{{copied:page}}"}, keep_as="result", **more)
    return await call(s, "record_stop")


async def main():
    s = build_server()
    await call(s, "record_start", slug="bad", title="bad")
    await call(s, "run_command", argv=[sys.executable, str(SHOP), "Lamp"], keep_as="page")
    await call(s, "save_text", name="page", text="{{copied:page}}")
    out = await call(s, "run_command", argv=[sys.executable, str(GUESS)])
    check("recording: a command that would look for the saved file itself is refused before it runs, and told how",
          not out["ok"] and "data=" in out["error"]["message"] and most_at_once() == 0)
    await call(s, "record_cancel")
    out = await call(s, "run_command", argv=[sys.executable, str(SHOP), "{{copied:page}}"])
    check("copied text still cannot be part of the command itself", not out["ok"])

    await record(s, "good", GOOD, repeatable=True)
    out = await rows(s, "good")
    folders = [p.read_text(encoding="utf-8").strip() for p in (RUN / "files" / "runs").glob("*/out.txt")]
    check("a Chop that keeps the contract: every run got its own data and result", right(out))
    check("each run wrote into a folder of its own", all(sum(f.startswith(n + " ") for f in folders) == 1 for n in NAMES))
    check("proven after two runs, and the next batch runs side by side", _store().latest_verified("good").side_by_side
          and "one_at_a_time" not in out and right(await rows(s, "good")) and most_at_once() > 1)

    await record(s, "guess", GUESS, repeatable=True)
    out = await rows(s, "guess")
    check("a program that ignores its data and takes the newest file: the test finds it, it stays one at a time and right",
          right(out) and not _store().latest_verified("guess").side_by_side and "guess" in out["one_at_a_time"])

    await record(s, "undeclared", GOOD)
    out = await rows(s, "undeclared")
    check("not declared repeatable: never run twice, one at a time", right(out) and most_at_once() == 1 and "undeclared" in out["one_at_a_time"])

    save_steps(_store(), "old", "recorded before the contract", "", [
        make_step("s001", "run_command", {"argv": [sys.executable, str(SHOP), {"$param": "product"}], "keep_as": "page"}),
        make_step("s002", "save_text", {"name": "page", "text": "{{copied:page}}"}),
        make_step("s003", "run_command", {"argv": [sys.executable, str(GUESS)], "keep_as": "result"})])
    out = await rows(s, "old")
    check("an older Chop still works, one at a time, with a warning", right(out) and most_at_once() == 1 and "old" in out["one_at_a_time"])
    card = next(c for c in (await call(s, "list_chops"))["data"]["chops"] if c["slug"] == "old")["card"]
    check("the list of Chops says so too", "one_at_a_time" in card)

    await call(s, "finish_job")  # forget the job so far
    await call(s, "run_command", argv=[sys.executable, str(SHOP), "Lamp"], keep_as="page")
    await call(s, "save_text", name="page", text="{{copied:page}}")
    await call(s, "run_command", argv=[sys.executable, str(GUESS)])
    out = await call(s, "finish_job", save_as="job", title="job")
    check("a finished job that breaks the contract is not offered as a Chop", not out["ok"] and "data=" in out["error"]["message"])


asyncio.run(main())
print(f"{sum(CHECKS)}/{len(CHECKS)}", flush=True)
os._exit(0 if len(CHECKS) == 10 and all(CHECKS) else 1)
