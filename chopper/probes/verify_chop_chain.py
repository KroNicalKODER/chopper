"""B26 part 1: chained Chops, copied text, text files, Chop cards and directions (no model calls, local pages only).

A local chat page streams each answer (a pause, then word by word). The probe plays the user with trusted input: teaches
"ask, press the page's own Copy button, save to a text file" and "paste the copy into a mail form"; then plays the agent.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_chop_chain.py [chat|app]   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path

PART = sys.argv[1] if len(sys.argv) > 1 else "all"  # "chat" and "app" are independent halves: run them side by side
RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime(f"%Y%m%d_%H%M%S_verify_chop_chain_{PART}")
RUN.mkdir(parents=True)
FILES = RUN / "files"
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_PROFILE_FILES_DIR=str(FILES),
                  CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_GUARD_ENABLED="false",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_VIEWER_PORT="8817", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_BROWSER_COPY_IDLE_S="6", CHOPPER_REPAIR_HOLD_S="0")
os.environ.setdefault("CHOPPER_REDACT_LAYERS", "vault_norm,context,known_secrets")  # quick; set it to run with the language model
from chopper.db.store import SqliteChopStore  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402
from chopper.trajectory import teach  # noqa: E402
from chopper.viewer import server as viewer  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

CHAT = """<!doctype html><title>Chat</title><div id=log></div>
<label>Message <input id=q></label>
<script>
let n = 0;
q.addEventListener('keydown', e => {
  if (e.key !== 'Enter' || !q.value) return;
  const t = q.value; q.value = ''; n++;
  const u = document.createElement('div'); u.className = 'turn'; u.dataset.role = 'user'; u.textContent = t; log.append(u);
  const a = document.createElement('div'); a.className = 'turn msg-' + n; a.dataset.role = 'assistant';
  const p = document.createElement('p'), l = document.createElement('p'); a.append(p, l); log.append(a);
  const words = ('Answer ' + n + ' to ' + t + ': the harbour opens at nine and closes late.').split(' ');
  const step = i => { if (i < words.length) { p.textContent += (i ? ' ' : '') + words[i]; setTimeout(step, 120, i + 1); }
    else { l.textContent = 'Second line ' + n; const b = document.createElement('button'); b.textContent = 'Copy';
      b.onclick = () => navigator.clipboard.writeText('**' + p.textContent + '**\\n\\n' + l.textContent); log.append(b); } };
  if (!t.includes('silent')) setTimeout(step, 2600, 0);
});
</script>"""
MAIL = """<!doctype html><title>Mail</title><p id=src>Original note {{vault:site.password}} end</p>
<label>To <input id=to></label><label>Body <textarea id=note></textarea></label>
<label>Secret <input id=s type=password value=not-a-secret></label>
<button onclick="fetch('/sent?to='+encodeURIComponent(to.value)+'&body='+encodeURIComponent(note.value))">Deliver</button>"""
STILL = """<!doctype html><title>Still</title><p>Price 100</p><p>Price 200</p><div role=group aria-label=Growing id=g>Growing</div><p id=c>Ends in 1000</p><script>
setInterval(() => c.textContent = 'Ends in ' + --left, 100);
let i = 0, left = 9999; const t = setInterval(() => { g.textContent += ' ' + 'abcd'[i++]; if (i > 3) clearInterval(t); }, 1500);</script>"""
SEEN, CHECKS = [], []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'} {time.monotonic() - T0:.0f}s: {name}", flush=True)


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        SEEN.append(self.path)
        return super().do_GET()

    def log_message(self, *a):
        pass


def user(fn, window="teach"):
    """The person: Playwright input is trusted. Returns what fn returned; raises if it failed."""
    box = []
    out = surface._run(window, lambda w: (box.append(fn(w.page)), {"ok": True})[1])
    assert out["ok"], out
    return box[0]


T0 = time.monotonic()


async def main():
    web = RUN / "web"
    web.mkdir()
    (web / "chat.html").write_text(CHAT, encoding="utf-8")
    (web / "mail.html").write_text(MAIL, encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(web)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    s = build_server()

    async def tool(name, /, **args):
        r = json.loads((await s.call_tool(name, args)).content[0].text)
        if not r["ok"]:
            print("   ", name, json.dumps(r["error"])[:400], flush=True)
        return r

    async def ref(window, word, action=None):
        r = await tool("find_elements", target={"surface": "browser", "window": window}, keywords=[word])
        return next(m["ref"] for m in r["data"]["results"][0]["matches"] if not action or action in m["actions"])

    try:
        store = SqliteChopStore()
        if PART != "app":
            # -- teach: ask, the page's own Copy button, save to a file
            assert teach.start(f"{base}/chat.html")["ok"]
            user(lambda p: p.context.grant_permissions(["clipboard-read", "clipboard-write"]))
            user(lambda p: (p.click("#q"), p.keyboard.type("tides"), p.keyboard.press("Enter")))
            user(lambda p: p.wait_for_selector("button", timeout=15000))
            user(lambda p: (p.click("text=Copy"), p.wait_for_timeout(500)))
            saved_step = teach.save_text("answers", False)
            st = teach.stop()
            tools = [x["tool"] for x in st["steps"]]
            out = teach.save(store, "ask-chat", "Ask the chat one question and copy the answer", {"1": "question"},
                             "Use the newest answer. It cannot upload files.")
            where = store.latest_verified("ask-chat").steps[2].inputs["where"]
            check(f"1 taught: ask, the Copy button became a copy step (no click), save to file ({tools}, {where})",
                  saved_step["ok"] and out["ok"] and tools == ["browser_navigate", "browser_type", "browser_copy_text", "save_text"]
                  and where["last"] and "assistant" in where["css"])

            # -- the card
            r = await tool("list_chops")
            c = r["data"]["chops"][0]["card"]
            check(f"2 the card tells the agent what it does ({c})", c["inputs"] == ["question"] and c["copies"] == ["answer"]
                  and c["saves_file"] and c["may_send"] and c["can_use_window"] and c["starts_at"] == "127.0.0.1"
                  and "newest answer" in c["directions"])

            # -- another question in a window of its own: closed afterwards
            r = await tool("replay", slug="ask-chat", params={"question": "ferries"})
            text = (FILES / "answers.txt").read_text(encoding="utf-8") if r["ok"] else ""
            check(f"3 a new question: the whole streamed answer is copied and saved ({text!r})",
                  r["ok"] and text == "Answer 1 to ferries: the harbour opens at nine and closes late.\n\nSecond line 1\n"
                  and r["data"]["model_calls"] == 0 and not any(w.startswith("r") for w in surface._WINDOWS))

            # -- several questions in one chat, then the agent goes on in the same tab
            loads, got = SEEN.count("/chat.html"), []
            for q in ("whales", "buoys", "lamps"):
                r = await tool("replay", slug="ask-chat", params={"question": q}, window="chat")
                got.append(r["ok"] and r["data"]["copied"]["answer"]["text"].split(":")[0])
                await tool("save_text", name="all", text="## " + q + "\n{{copied:answer}}", append=True)
            steps = r["data"]["steps"] if r["ok"] else []
            check(f"4 three questions in one chat: each copied its own new answer, the page loaded once ({got})",
                  got == ["Answer 1 to whales", "Answer 2 to buoys", "Answer 3 to lamps"]
                  and SEEN.count("/chat.html") == loads + 1 and steps[0].get("skipped") and steps[-1].get("skipped"))
            joined = (FILES / "all.txt").read_text(encoding="utf-8")
            check("5 the three answers are in one file, and earlier files were not overwritten",
                  all(f"Answer {i} to {q}" in joined for i, q in ((1, "whales"), (2, "buoys"), (3, "lamps")))
                  and joined.count("Second line") == 3 and "ferries" in (FILES / "answers.txt").read_text(encoding="utf-8")
                  and (FILES / "answers-4.txt").exists())
            r = await tool("browser_type", ref=await ref("chat", "Message", "type"), text="again", submit=True, window="chat")
            check("6 the window stayed open for the agent, who goes on in the same chat", r["ok"] and surface.is_open("chat"))

            # -- no new answer: the old one must not pass for it
            r = await tool("replay", slug="ask-chat", params={"question": "silent one"}, window="quiet")
            r2 = await tool("replay", slug="ask-chat", params={"question": "boats"}, window="quiet")
            r3 = await tool("replay", slug="ask-chat", params={"question": "silent two"}, window="quiet")
            codes = [((x.get("error") or {}).get("details") or {}).get("step_error", {}).get("code") for x in (r, r3)]
            check(f"7 no answer, or only an old one on the page: stops instead of copying the old answer ({codes})",
                  codes == ["TIMEOUT", "TIMEOUT"] and r2["ok"] and "boats" in r2["data"]["copied"]["answer"]["text"]
                  and surface.is_open("quiet"))

            # -- in parallel, each run keeps its own text
            before = set(FILES.glob("answers*.txt"))
            r = await tool("replay_many", runs=[{"slug": "ask-chat", "params": {"question": q}} for q in ("reefs", "gulls")])
            new = sorted(p.read_text(encoding="utf-8").split(":")[0] for p in set(FILES.glob("answers*.txt")) - before)
            check(f"8 two runs at once each save their own answer ({new})", r["data"]["all_ok"]
                  and new == ["Answer 1 to gulls", "Answer 1 to reefs"]
                  and [x["copied"]["answer"]["text"].split(":")[0] for x in r["data"]["runs"]] == ["Answer 1 to reefs", "Answer 1 to gulls"])

        if PART != "chat":
            # -- the wait before a copy: not twice for a text that stands still, in full for an answer that pauses
            (web / "still.html").write_text(STILL, encoding="utf-8")
            await tool("browser_navigate", url=f"{base}/still.html", window="st")
            took = []
            for name, word in (("one", "Price 100"), ("two", "Price 200"), ("three", "Growing")):
                at = await ref("st", word)
                t = time.monotonic()
                r = await tool("browser_copy_text", name=name, ref=at, window="st")
                took.append((round(time.monotonic() - t, 2), r["data"]["text"]))
            t = time.monotonic()
            r = await tool("browser_wait", window="st", timeout_s=15)
            check(f"8c a page with a countdown counts as still ({round(time.monotonic() - t, 1)} s)", r["ok"] and time.monotonic() - t < 8)
            await tool("browser_close", window="st")
            check(f"8b a still text is copied at once the second time, one that pauses for 1.5 s is waited for ({took})",
                  took[0][0] >= 1.9 and took[1][0] < 1 and took[2][0] > 2 and took[2][1] == "Growing a b c d")
            # -- pasting a copy, and what a page may not do with it
            assert teach.start(f"{base}/mail.html")["ok"]
            assert teach.pick()["ok"]
            user(lambda p: (p.hover("#src"), p.click("#src"), p.wait_for_timeout(300)))
            user(lambda p: (p.click("#note"), p.keyboard.type(p.inner_text("#src"))))
            user(lambda p: (p.click("#to"), p.keyboard.type("a@example.com")))
            user(lambda p: (p.click("text=Deliver"), p.wait_for_timeout(300)))
            st = teach.stop()
            texts = [(x["tool"], x["text"]) for x in st["steps"]]
            teach.save(store, "forward-note", "Forward the note", {"3": "to"})
            (web / "mail.html").write_text(MAIL.replace("Original note", "Changed note"), encoding="utf-8")
            SEEN.clear()
            r = await tool("replay", slug="forward-note", params={"to": "b@example.com"})
            sent = [x for x in SEEN if x.startswith("/sent")]
            check(f"9 a picked text pasted into a field: the replay pastes the new text, vault-like words in it stay words ({texts}, {sent})",
                  texts[2] == ("browser_type", "{{copied:answer}}") and r["ok"] and len(sent) == 1
                  and "Changed%20note%20%7B%7Bvault" in sent[0] and "b%40example.com" in sent[0])
            r1 = await tool("run_command", argv=["python", "-c", "{{copied:answer}}"])
            r2 = await tool("save_text", name="x", text="{{copied:nothing}}")
            await tool("save_text", name="scratch", text="a file to list")
            r3 = await tool("save_text", name="..\\x", text="hi")
            await tool("browser_navigate", url=f"{base}/mail.html", window="m")
            r4 = await tool("browser_copy_text", name="pw", ref=await ref("m", "Secret"), window="m")
            check("10 refused: a copied text in a command, an unknown copy, a path as a file name, a password field",
                  not any(x["ok"] for x in (r1, r2, r3, r4)) and "not-a-secret" not in json.dumps(r4))

            # -- the agent records the same thing itself
            await tool("record_start", slug="agent-ask", title="Ask", params={"question": "sails"}, directions="By the agent")
            await tool("browser_navigate", url=f"{base}/chat.html", window="rec")
            await tool("browser_type", ref=await ref("rec", "Message", "type"), text="sails", submit=True, window="rec")
            await asyncio.sleep(5)
            r = await tool("find_elements", target={"surface": "browser", "window": "rec"}, keywords=["Answer 1 to sails"])
            await tool("browser_copy_text", name="answer", ref=r["data"]["results"][0]["matches"][0]["ref"], wider=1, window="rec")
            await tool("browser_close", window="rec")
            await tool("record_stop")
            r = await tool("replay", slug="agent-ask", params={"question": "masts"})
            check("11 a copy the agent recorded replays with another question", r["ok"] and
                  r["data"]["copied"]["answer"]["text"].startswith("Answer 1 to masts") and "Second line" in r["data"]["copied"]["answer"]["text"])

            # -- the app: teach buttons, directions, files; a DB made before this change
            threading.Thread(target=viewer.main, daemon=True).start()
            await asyncio.sleep(2)
            async with async_playwright() as pw:
                b = await pw.chromium.launch()
                page = await b.new_page(viewport={"width": 1500, "height": 950})
                page.set_default_timeout(15000)
                await page.goto("http://127.0.0.1:8817/")
                await page.click("#nav-teach")
                await page.fill("#teachbody input", f"{base}/mail.html")
                await page.click("#teachbody button")
                await page.click("text=Copy a text", timeout=30000)
                await page.wait_for_selector("text=point at the text", timeout=8000)
                user(lambda p: (p.hover("#src"), p.click("#src"), p.wait_for_timeout(300)))
                await page.fill("[aria-label='Text file name']", "note", timeout=8000)
                await page.click("text=Save to text file")
                await page.wait_for_function("document.querySelectorAll('#teachbody li').length >= 3", timeout=8000)
                await page.screenshot(path=str(RUN / "teach_copy.png"))
                await page.click("text=Stop teaching")
                await page.fill("[aria-label='Chop name']", "note-copy")
                await page.fill("[aria-label='Chop title']", "Copy the note to a file")
                await page.fill("[aria-label='Any directions for Chopper?']", "Close the popup first.")
                await page.screenshot(path=str(RUN / "teach_directions.png"))
                await page.click("text=Save Chop")
                await page.wait_for_selector("#teachbody >> text=Saved", timeout=8000)
                await page.evaluate("showView('view-chops')")
                await page.wait_for_selector("text=Close the popup first.", timeout=8000)
                box = page.locator(".chop", has_text="forward-note")
                await box.locator("text=Add directions").click()
                await page.fill("[aria-label='Directions for forward-note']", "Edited by the user.")
                await page.click(".dirform >> text=Save")
                await page.wait_for_selector(".dirs >> text=Edited by the user.", timeout=8000)
                await page.screenshot(path=str(RUN / "chops_view.png"))
                listed = await page.inner_text("#chops")
                await b.close()
            check("12 the app: Copy a text, Save to text file, directions saved and edited, files listed",
                  store.directions("note-copy") == "Close the popup first." and store.directions("forward-note") == "Edited by the user."
                  and "scratch.txt" in listed)
    finally:
        teach.discard()
        surface.shutdown()
        httpd.shutdown()
    real = Path(__file__).resolve().parents[2] / "data" / "chopper.db"
    if real.exists() and PART != "chat":
        with sqlite3.connect(f"file:{real}?mode=ro", uri=True) as src, sqlite3.connect(RUN / "copy.db") as dst:
            src.backup(dst)
            n = dst.execute("SELECT count(*) FROM chop").fetchone()[0]
        old = SqliteChopStore(RUN / "copy.db")
        rows = old.list_chops()
        old.close()
        with sqlite3.connect(RUN / "copy.db") as db:
            fine = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        check(f"13 a copy of the real database migrates, all {n} Chops kept", fine and len(rows) == n)
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    code = 0 if asyncio.run(main()) else 1
    shutil.rmtree(RUN / "logs", ignore_errors=True)
    raise SystemExit(code)
