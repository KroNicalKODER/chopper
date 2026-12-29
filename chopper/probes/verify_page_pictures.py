"""B26 part 3a: the agent sees a page as a picture only on sites the user allowed in the Chopper app.

Through the MCP tool layer, scratch DB, vault and logs, headless private Chromium; two local "sites" (127.0.0.1 and
localhost), the Chopper app as a subprocess, its own buttons clicked by a headless page.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_page_pictures.py   (cwd = chopper/)
"""
import asyncio
import base64
import http.client
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_page_pictures")
RUN.mkdir(parents=True)
PORT = 8811
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(
    CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_DB=str(RUN / "chopper.db"),
    CHOPPER_VAULT_DB=str(RUN / "vault.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true",
    CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium", CHOPPER_TASKS_OPEN_VIEWER="false",
    CHOPPER_SCREENS_HANDOVER="false", CHOPPER_BROWSER_PICTURE_SITES_FILE=str(RUN / "page_pictures.json"),
    CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"),
    CHOPPER_REDACT_LAYERS="vault_norm,context,known_secrets,rarity")
from PIL import Image  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

from chopper.db import vault_store  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.trajectory.record import RECORDER  # noqa: E402

BOX = "position:absolute;left:20px;width:400px;height:40px;border:0;padding:0;background:#fff;"
PAGE = (f"<title>insights</title><body style='margin:0;background:#fff'>"
        "<div style='position:absolute;left:0;top:0;width:300px;height:150px;background:rgb(0,160,60)'></div>"
        f"<input type=password value=not-a-secret aria-label=Password style='{BOX}top:200px'>"
        f"<input value='code tok-9911-zz' aria-label=Token style='{BOX}top:260px'>"
        f"<input value='plain words' aria-label=Plain style='{BOX}top:320px'>")
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def log_message(self, *a):
        pass


def check(name, cond, info=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


async def call(s, name, **args):
    res = await s.call_tool(name, args)
    out = json.loads(res.content[0].text)
    pics = [c for c in res.content[1:] if c.type == "image"]
    print(f"== {name} ok={out['ok']} pictures={len(pics)} " + json.dumps(out["data"] if out["ok"] else out["error"])[:230], flush=True)
    return out, base64.b64decode(pics[0].data) if pics else None


async def look(s, window):
    return await call(s, "browser_screenshot", reason="read the reach chart", window=window)


def tid(out):
    return ((out.get("error") or {}).get("details") or {}).get("task_id")


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read())


async def press(app, s, task, label, shot=None):
    card = app.locator(f'.task[data-id="{task}"]')
    await card.wait_for(timeout=15000)
    text = await card.inner_text()
    if shot:
        await app.screenshot(path=str(RUN / shot))
    await card.get_by_role("button", name=label).click()
    out, _ = await call(s, "wait_for_user_tasks", task_ids=[task], timeout_s=20)
    return out["data"]["tasks"][0]["state"], text


async def main():
    web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    a, b = (f"http://{h}:{web.server_port}/" for h in ("127.0.0.1", "localhost"))
    vault_store.set_item("site.token", "Token", "credential", "tok-9911-zz")
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        async with async_playwright() as pw:
            chrome = await pw.chromium.launch()
            app = await chrome.new_page(viewport={"width": 1500, "height": 950})
            for _ in range(60):
                try:
                    await app.goto(f"http://127.0.0.1:{PORT}/")
                    break
                except Exception:
                    await asyncio.sleep(0.5)

            await call(s, "browser_navigate", url=a, window="one")
            out, pic = await look(s, "one")
            again, _ = await look(s, "one")
            check("1 not allowed yet: a task, no picture, asked once", out["error"]["code"] == "APPROVAL" and pic is None
                  and tid(out) and tid(again) == tid(out))
            state, text = await press(app, s, tid(out), "Allow for this job", "card.png")
            check("2 the card names the site, the reason and the risk", state == "approved" and "127.0.0.1" in text
                  and "read the reach chart" in text and "cannot be hidden" in text and "may keep copies" in text)

            RECORDER.start("pics", "pics")
            out, pic = await look(s, "one")
            steps = RECORDER.cancel()
            img = Image.open(io.BytesIO(pic)) if pic else None
            if img:
                img.convert("RGB").save(RUN / "picture.png")
                px = img.convert("RGB")
                green, pwd, token, plain = (px.getpixel(p) for p in ((100, 80), (300, 220), (300, 280), (300, 340)))
            check("3 the picture shows the page", img and out["ok"] and abs(green[1] - 160) < 12 and green[0] < 12
                  and img.size == (out["data"]["width"], out["data"]["height"]), f"{img and img.size}")
            check("4 password and vault value are black, a plain field is not", img and max(pwd) < 12 and max(token) < 12
                  and min(plain) > 240, f"{pwd} {token} {plain}")
            check("5 looking is not a recorded step", steps == 0)

            await call(s, "browser_navigate", url=b, window="one")
            out, pic = await look(s, "one")
            check("6 another site in the same window asks again", tid(out) and pic is None)
            state, _ = await press(app, s, tid(out), "Don't allow")
            out, pic = await look(s, "one")
            check("7 refused: no picture and no second question", state == "rejected" and pic is None
                  and out["error"]["code"] == "POLICY" and not api("GET", "/api/tasks")[1]["tasks"])

            await call(s, "browser_navigate", url=a, window="two")
            out, pic = await look(s, "two")
            covered = out["ok"] and pic
            await call(s, "finish_job")
            await call(s, "browser_navigate", url=a, window="two")
            asked = await asyncio.gather(look(s, "two"), look(s, "two"))
            out, pic = asked[0]
            check("8 one Allow covers the job's other windows, and ends with the job", covered and tid(out) and pic is None
                  and tid(asked[1][0]) == tid(out))
            state, _ = await press(app, s, tid(out), "Always allow 127.0.0.1")
            await call(s, "browser_navigate", url=a, window="three")
            _, pic2 = await look(s, "two")
            _, pic3 = await look(s, "three")
            check("9 always: every window, no question", state == "approved" and pic2 and pic3)

            await app.click("#chromemode")
            await app.get_by_role("button", name="Remove 127.0.0.1").wait_for(timeout=10000)
            await app.screenshot(path=str(RUN / "always_list.png"))
            await app.get_by_role("button", name="Remove 127.0.0.1").click()
            await app.locator("#picsites").wait_for(state="hidden", timeout=10000)
            out, pic = await look(s, "three")
            check("10 removed in the app: asks again", tid(out) and pic is None)

            await call(s, "browser_navigate", url=a, window="four")
            held, _ = await call(s, "run_command", argv=[*(["cmd", "/c", "del"] if sys.platform == "win32" else ["rm"]), str(RUN / "nothing.txt")])
            status, _ = api("POST", "/api/tasks/decide", {"id": tid(held), "decision": "always"})
            check("11 'always' is refused for an ordinary approval", tid(held) and status == 400)
            api("POST", "/api/tasks/decide", {"id": tid(held), "decision": "reject"})

            await call(s, "browser_navigate", url=f"http://127.0.0.1:{PORT}/", window="four")
            seen, _ = await call(s, "find_elements", target={"surface": "browser", "window": "four"}, keywords=["Allow"])
            key, _ = await call(s, "browser_press_key", key="Tab", window="four")
            shot, _ = await look(s, "four")
            check("12 the agent cannot look at or work the Chopper app", all(
                not o["ok"] and o["error"]["code"] == "POLICY" for o in (seen, key, shot)))
            await chrome.close()
        with sqlite3.connect(RUN / "chopper.db") as con:
            kinds = [k for (k,) in con.execute("SELECT kind FROM audit_event ORDER BY at")]
        check("13 every answer and every picture is in the audit log", kinds.count("page_picture") == 4 and {
            "pictures_allowed_job", "pictures_allowed_always", "pictures_refused", "pictures_removed"} <= set(kinds), kinds)
    finally:
        for w in ("one", "two", "three", "four"):
            await call(s, "browser_close", window=w)
        viewer.terminate()
        web.shutdown()
    print(f"{sum(ok for _, ok in CHECKS)}/{len(CHECKS)} artifacts: {RUN}")
    sys.exit(0 if len(CHECKS) == 13 and all(ok for _, ok in CHECKS) else 1)


asyncio.run(main())
