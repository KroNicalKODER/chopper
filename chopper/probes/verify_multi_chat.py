"""Chat tabs in Mission Control (2026-11-07): up to CHOPPER_AGENT_MAX_CHATS chats, each its own agent, working at once.
Stub agent (no model calls) replying after a delay; a headless page clicks the tabs.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_multi_chat.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_multi_chat")
RUN.mkdir(parents=True)
PORT = 8805
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_AGENT_STUB_DELAY_S="3", CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_AGENT_MAX_CHATS="3",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"),
                  CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")

from playwright.async_api import async_playwright  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def texts(chat):
    return [e["text"] for e in api("GET", f"/api/chat?chat={chat}&since=0")[1]["events"] if e["kind"] == "text"]


async def main():
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    try:
        await asyncio.sleep(3)
        api("GET", "/api/chat?chat=c1&since=0")  # the first chat exists on first use
        new = [api("POST", "/api/chat/new") for _ in range(3)]
        check(f"1 '+ New chat' opens c2 and c3, a fourth is refused at the limit ({[n[1].get('chat') or n[0] for n in new]})",
              new[0][1].get("chat") == "c2" and new[1][1].get("chat") == "c3" and new[2][0] == 409)

        for chat in ("c1", "c2", "c3"):
            api("POST", "/api/chat", {"chat": chat, "message": f"hello from {chat}"})
        busy = [c["busy"] for c in api("GET", "/api/chats")[1]["chats"]]
        await asyncio.sleep(4)
        replies = {c: texts(c) for c in ("c1", "c2", "c3")}
        check(f"2 three chats work at once and each answer lands only in its own chat (busy {busy})",
              busy == [True, True, True] and all(replies[c] == [f"stub agent received: hello from {c}"] for c in replies))

        code, out = api("POST", "/api/chat", {"chat": "c2", "message": "again"})
        api("POST", "/api/chat/stop", {"chat": "c2"})
        others = [c["busy"] for c in api("GET", "/api/chats")[1]["chats"] if c["id"] != "c2"]
        check("3 Stop on one chat stops only that chat", code == 200 and others == [False, False]
              and not next(c for c in api("GET", "/api/chats")[1]["chats"] if c["id"] == "c2")["busy"])

        api("POST", "/api/chat/close", {"chat": "c2"})
        ids = [c["id"] for c in api("GET", "/api/chats")[1]["chats"]]
        again = api("POST", "/api/chat/new")[1].get("chat")
        check(f"4 closing a chat frees its slot; a new chat starts empty ({ids} -> {again}, {texts('c2')})",
              ids == ["c1", "c3"] and again == "c2" and texts("c2") == [])

        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.wait_for_timeout(2500)
            tabs = await page.locator("#chattabs .tab").count()
            add_disabled = await page.locator("#chattabs > button").is_disabled()
            await page.locator("#chattabs .tab .t", has_text="hello from c3").click()
            await page.wait_for_timeout(1500)
            shown = await page.locator("#chatlog").inner_text()
            await page.fill("#chatin", "typed in the c3 tab")
            await page.keyboard.press("Enter")
            await page.wait_for_timeout(4500)
            await page.screenshot(path=str(RUN / "multi_chat.png"))
            # 7 the agent's Markdown is rendered (the stub echoes it): a wide table scrolls inside the bubble, HTML is escaped
            wide = " | ".join(f"column {i} with a long header" for i in range(8))
            md = (f"table\n\n| {wide} |\n|{'---|' * 8}\n| {' | '.join('x' for _ in range(8))} |\n\n"
                  "<img src=x onerror=\"window.pwned=1\"> **bold**")
            api("POST", "/api/chat", {"chat": "c3", "message": md})
            await page.wait_for_timeout(4500)
            table = page.locator("#chatlog .msg.md table").last
            scrolls = await table.evaluate("t => t.scrollWidth > t.clientWidth && getComputedStyle(t).overflowX === 'auto'")
            bubble_fits = await page.evaluate("() => { const l = document.querySelector('#chatlog'); return l.scrollWidth <= l.clientWidth + 1; }")
            injected = await page.evaluate("() => !!window.pwned || !!document.querySelector('#chatlog img')")
            bold = await page.locator("#chatlog .msg.md strong", has_text="bold").count()
            await table.scroll_into_view_if_needed()
            await page.screenshot(path=str(RUN / "chat_markdown.png"))
            await b.close()
        check(f"7 Markdown replies render: a wide table scrolls inside its bubble, bold works, HTML stays text "
              f"(scrolls {scrolls}, fits {bubble_fits}, injected {injected}, bold {bold})",
              scrolls and bubble_fits and not injected and bold >= 1)
        check(f"5 the page shows 3 tabs with '+ New chat' disabled, a tab shows only its own chat ({tabs}, {add_disabled})",
              tabs == 3 and add_disabled and "hello from c3" in shown and "hello from c1" not in shown)
        check("6 a message typed in a tab goes to that chat's agent",
              "stub agent received: typed in the c3 tab" in texts("c3") and "typed in the c3 tab" not in " ".join(texts("c1")))

        before = {c: texts(c) for c in ("c1", "c2", "c3")}
        viewer.terminate()
        viewer.wait(10)
        viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                                  stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr2.log", "w"))
        await asyncio.sleep(3)
        ids = [c["id"] for c in api("GET", "/api/chats")[1]["chats"]]
        events = api("GET", "/api/chat?chat=c3&since=0")[1]["events"]
        api("POST", "/api/chat/close", {"chat": "c1"})
        check(f"8 after a restart the chats come back with their replies, rendered ({ids}); a closed chat stays closed",
              ids == ["c1", "c2", "c3"] and {c: texts(c) for c in ("c2", "c3")} == {c: before[c] for c in ("c2", "c3")}
              and any("<table>" in e.get("html", "") for e in events)
              and not (Path(os.environ["CHOPPER_LOGS_DIR"]) / "chats" / "c1.jsonl").exists())
    finally:
        viewer.terminate()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
