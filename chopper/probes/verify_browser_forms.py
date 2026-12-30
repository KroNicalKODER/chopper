"""B12 browser forms: browser_select_option / browser_check with readback, browser_press_key, recorded and replayed with a
new dropdown value, and taught by hand (Teach mode) with trusted keyboard/mouse input.
Through the MCP tool layer, scratch DB and logs, headless private Chromium, a local form page, guard on.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_browser_forms.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_browser_forms")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_REPAIR_HOLD_S="0",
                  CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium",
                  CHOPPER_GUARD_ENABLED="true", CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false")
from chopper.core import usertasks  # noqa: E402
from chopper.db.store import SqliteChopStore  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402
from chopper.trajectory import teach  # noqa: E402

PAGE = """<!doctype html><title>Apply</title><h1>Application</h1>
<form onsubmit="event.preventDefault()">
<label>Level <select id=country onchange=upd()><option value="">Choose</option><option value=jr>Junior</option>
<option value=mid>Mid level</option><option value=sr>Senior</option></select></label>
<label><input type=checkbox id=remote onchange=upd()> Open to remote work</label>
<fieldset><legend>Willing to relocate?</legend>
<label><input type=radio name=rel id=ry value=yes onchange=upd()> Yes</label>
<label><input type=radio name=rel id=rn value=no onchange=upd()> No</label></fieldset>
<label><input type=checkbox id=terms> I agree to the terms</label>
<label>Privacy policy <select id=policy onchange="keys.textContent+=' policy='+policy.value"><option value="">Choose</option>
<option value=yes>I Agree</option></select></label>
<div><p>If you agree with our Privacy Policy, please check the box below. Our policy is long, so these words are longer than a label may be.</p><div><select id=bare><option value="">Select...</option><option>I Agree</option></select></div></div>
<label>Notes <input id=notes></label>
</form>
<div role=combobox aria-label="Fancy picker" tabindex=0>Pick</div>
<output id=out aria-label="Summary">none</output><output id=keys aria-label="Keys">keys:</output>
<script>
function upd(){out.textContent=[country.selectedOptions[0].label, remote.checked?'remote':'office',
  ry.checked?'relocate':rn.checked?'stay':'unsure'].join(' | ')}
addEventListener('keydown', e => { keys.textContent += ' ' + e.key })
</script>"""
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


async def call(s, tool, /, **args):
    out = json.loads((await s.call_tool(tool, args)).content[0].text)
    print(f"== {tool} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:300])
    return out


async def ref(s, keyword, role=None):
    found = await call(s, "find_elements", target={"surface": "browser"}, keywords=[keyword])
    matches = found["data"]["results"][0]["matches"]
    return next(m["ref"] for m in matches if role is None or m["path"].rsplit(" > ", 1)[-1].startswith(role))


async def text(s, keyword):
    return (await call(s, "browser_read_text", ref=await ref(s, keyword)))["data"]["text"]


def user(fn):
    return surface._run("teach", lambda w: (fn(w.page), {"ok": True})[1])


async def main():
    web = RUN / "web"
    web.mkdir()
    (web / "index.html").write_text(PAGE, encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        type("H", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None}), directory=str(web)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}/index.html"
    s = build_server()
    try:
        await call(s, "browser_navigate", url=url)
        sel = await call(s, "browser_select_option", ref=await ref(s, "Level", "combobox"), value="mid LEVEL")
        by_value = await call(s, "browser_select_option", ref=await ref(s, "Level", "combobox"), value="sr")
        bad = await call(s, "browser_select_option", ref=await ref(s, "Level", "combobox"), value="Mars")
        fancy = await call(s, "browser_select_option", ref=await ref(s, "Fancy picker"), value="x")
        check("1 select by label (any case) and by value read back; an unknown option and a custom dropdown are refused",
              sel["ok"] and sel["data"]["value_verified"] and by_value["ok"] and await text(s, "Summary") == "Senior | office | unsure"
              and not bad["ok"] and bad["error"]["details"]["options"] == 4 and not fancy["ok"]
              and "not a native dropdown" in fancy["error"]["message"])

        on = await call(s, "browser_check", ref=await ref(s, "Open to remote work"), checked=True)
        again = await call(s, "browser_check", ref=await ref(s, "Open to remote work"), checked=True)
        radio = await call(s, "browser_check", ref=await ref(s, "Yes", "radio"), checked=True)
        summary = await text(s, "Summary")
        off = await call(s, "browser_check", ref=await ref(s, "Open to remote work"), checked=False)
        button = await call(s, "browser_check", ref=await ref(s, "Fancy picker"), checked=True)
        check(f"2 checkbox on (read back), on again unchanged, radio Yes, off again; a non-checkbox refused ({summary})",
              on["ok"] and not on["data"].get("unchanged") and again["data"].get("unchanged") and radio["ok"]
              and summary == "Senior | remote | relocate" and off["ok"] and "office" in await text(s, "Summary")
              and not button["ok"])

        terms = await call(s, "browser_check", ref=await ref(s, "I agree to the terms"), checked=True)
        check("3 checking 'I agree to the terms' waits for the user's approval (task id), not ticked",
              not terms["ok"] and terms["error"]["code"] == "APPROVAL" and terms["error"]["details"].get("task_id"))

        agree = await call(s, "browser_select_option", ref=await ref(s, "Privacy policy", "combobox"), value="I Agree")
        before = await text(s, "Keys")
        task_id = agree["error"]["details"].get("task_id") if not agree["ok"] else None
        if task_id:
            usertasks.decide(task_id, "approve")
            await call(s, "wait_for_user_tasks", timeout_s=20)
        check("3b choosing 'I Agree' in a drop-down waits too, and is chosen only after Approve",
              task_id and "policy=yes" not in before and "policy=yes" in await text(s, "Keys"))

        nameless = await call(s, "find_elements", target={"surface": "browser"}, keywords=["combobox"])
        bare = next(m["ref"] for m in nameless["data"]["results"][0]["matches"] if m["path"].endswith("> combobox"))
        card = await call(s, "browser_select_option", ref=bare, value="I Agree")
        check(f"3c the card for a list without a name says what it is about ({card['error']['message'][:160]})",
              "agree with our Privacy Policy" in card["error"]["message"])

        await call(s, "browser_type", ref=await ref(s, "Notes", "textbox"), text="hello")
        keys = [await call(s, "browser_press_key", key=k) for k in ("ArrowLeft", "Control+A", "Escape")]
        enter = await call(s, "browser_press_key", key="Enter")
        log = await text(s, "Keys")
        check(f"4 browser_press_key: keys reached the page in order, Enter in a form field is held ({log})",
              all(k["ok"] for k in keys) and log.endswith("ArrowLeft Control A Escape")
              and not enter["ok"] and enter["error"]["code"] == "APPROVAL")

        await call(s, "record_start", slug="apply-form", title="probe: level, remote, relocate", params={"level": "Junior"})
        await call(s, "browser_navigate", url=url)
        await call(s, "browser_select_option", ref=await ref(s, "Level", "combobox"), value="Junior")
        await call(s, "browser_check", ref=await ref(s, "Open to remote work"), checked=True)
        await call(s, "browser_check", ref=await ref(s, "No", "radio"), checked=True)
        await call(s, "browser_read_text", ref=await ref(s, "Summary"))
        await call(s, "browser_close")
        rec = await call(s, "record_stop")
        reads = []
        for level in ("Mid level", "Senior"):
            r = await call(s, "replay", slug="apply-form", params={"level": level})
            reads.append([o["text"] for o in r["data"]["steps"] if "text" in o] if r["ok"] else r["error"])
        check(f"5 recorded select + check + radio replayed with new dropdown values, 0 model calls ({rec['data']}, {reads})",
              rec["ok"] and rec["data"]["params"] == ["level"]
              and "browser_select_option" in rec["data"]["actions"] and "browser_check" in rec["data"]["actions"]
              and reads == [["Mid level | remote | stay"], ["Senior | remote | stay"]])

        await call(s, "record_start", slug="apply-choice", title="probe: a choice as a param", params={"move": "No"})
        await call(s, "browser_navigate", url=url)
        await call(s, "browser_check", ref=await ref(s, "No", "radio"), checked=True)
        await call(s, "browser_read_text", ref=await ref(s, "Summary"))
        await call(s, "browser_close")
        rec, reads = await call(s, "record_stop"), []
        for move in ("Yes", "No", "Perhaps"):
            r = await call(s, "replay", slug="apply-choice", params={"move": move})
            reads.append([o["text"] for o in r["data"]["steps"] if "text" in o][0].split(" | ")[-1] if r["ok"] else r["error"]["code"])
        check(f"5b a recorded choice is a param: another value picks another button, an unknown one stops ({reads})",
              rec["data"]["params"] == ["move"] and reads == ["relocate", "stay", "REPLAY"])

        out = teach.start(url)
        user(lambda p: (p.focus("#country"), p.keyboard.type("Mid")))
        user(lambda p: p.click("#remote"))
        user(lambda p: p.click("text=No"))  # the label: the radio's change is the step
        user(lambda p: (p.click("#notes"), p.keyboard.type("ok"), p.keyboard.press("Tab")))
        time.sleep(1.5)
        st = teach.stop()
        steps = [(x["tool"], x["label"], x["text"], x["checked"]) for x in st["steps"]]
        print(json.dumps(steps, indent=1))
        check(f"6 Teach records a dropdown pick, a tick and a radio as their own steps ({steps})",
              out.get("ok") and [x[0] for x in steps] == ["browser_navigate", "browser_select_option", "browser_check",
                                                           "browser_check", "browser_type"]
              and steps[1][1:3] == ('combobox "Level"', "Mid level") and steps[2][1] == 'checkbox "Open to remote work"'
              and steps[2][3] is True and steps[3][1] == 'radio "No"' and steps[3][3] is True)
        saved = teach.save(SqliteChopStore(), "taught-apply", "Taught: apply form", {"1": "level"})
        r = await call(s, "replay", slug="taught-apply", params={"level": "Senior"})
        check(f"7 the taught Chop (dropdown as an input) replays with another level ({saved})",
              saved["ok"] and saved["params"] == ["level"] and r["ok"] and r["data"]["state"] == "completed")
    finally:
        teach.discard()
        surface.shutdown()
        httpd.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
