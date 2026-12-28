"""B25: Chopper's Chrome extension, in the installed Google Chrome on a scratch profile (never the user's own).

The scratch Chrome plays the user's: it holds a page of "theirs" with a cookie. The Chopper app (subprocess, stub agent)
gets the setup and the approvals through its page; the MCP tool layer drives local pages. Everything is under the run folder.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_extension.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_extension")
RUN.mkdir(parents=True)
PORT = 8815
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_BROWSER_HEADLESS="false",
                  CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_MODE="chrome", CHOPPER_BROWSER_EXTENSION="true",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "separate"), CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"), CHOPPER_SCREENS_HANDOVER="false")

import websockets  # noqa: E402
import win32gui  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import bridge, surface  # noqa: E402

SENT: list[str] = []
ORDERS: list[str] = []
PAGES = {
    "/mine": "<title>mine</title><p>The user's own page</p>",
    "/form": ("<title>form</title><form method=post action=/sent><label>Message <input name=m></label>"
              "<button type=submit>Go</button></form><button type=button onclick=\"this.textContent='pressed '+event.isTrusted\">"
              "Press me</button>"),
    "/sneaky": ("<title>sneaky</title><form id=f method=post action=/sent><input name=m value=x></form>"
                "<button type=button onclick='f.submit()'>Next</button>"),
    "/teach": ("<title>teach</title><label>Customer <input id=c></label><label>Password <input type=password id=p></label>"
               "<button type=button onclick=\"fetch('/order?c='+encodeURIComponent(c.value))\">Add</button>"),
    "/links": ("<title>links</title><a href=/end target=_blank>New tab link</a><a href=/end target=_blank rel=noopener>Without opener</a>"
               "<button type=button onclick=\"window.open('/end')\">Script tab</button>"
               "<button type=button onclick=\"const n=window.open('','_blank');setTimeout(()=>{n.location.href='/end'},600)\">Later tab</button>"),
    "/end": "<title>end</title><p>final page</p>",
    "/slow": ("<title>slow</title><p id=l>Loading</p><p id=a></p><script>setTimeout(()=>{l.remove();let i=0;"
              "const t=setInterval(()=>{a.textContent+=' word'+(++i);if(i==12)clearInterval(t)},250)},1500)</script>"),
}
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def _reply(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Set-Cookie", "session=users-secret; HttpOnly")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path.startswith("/order"):
            ORDERS.append(self.path)
        self._reply(PAGES.get(urlparse(self.path).path, "<title>ok</title>"))

    def do_POST(self):
        SENT.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
        self._reply("<title>sent</title><p>received</p>")

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:220], flush=True)
    return out


async def ref(s, keyword, window="main", action=None):
    found = await call(s, "find_elements", target={"surface": "browser", "window": window}, keywords=[keyword])
    return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if not action or action in m["actions"])


async def until(cond, timeout=15):
    for _ in range(int(timeout / 0.25)):
        if got := cond():
            return got
        await asyncio.sleep(0.25)
    return None


async def refused(url, **kw):
    try:
        async with websockets.connect(url, **kw):
            return False
    except websockets.InvalidStatus as exc:
        return exc.response.status_code == 403


def reg_value():
    out = subprocess.run(["reg", "query", bridge._REG[0], "/ve"], capture_output=True, text=True, errors="replace").stdout
    return out.split("REG_SZ", 1)[1].strip() if "REG_SZ" in out else None


async def main():
    before = reg_value()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        async with async_playwright() as pw:
            head = await pw.chromium.launch()
            app = await head.new_page(viewport={"width": 1500, "height": 950})
            await asyncio.sleep(3)
            await app.goto(f"http://127.0.0.1:{PORT}/")

            # 1 setup: risks first
            label = app.locator("#browserlabel")
            await app.wait_for_function("document.getElementById('browserlabel').textContent.includes('separate')")
            await app.click("#chromemode")
            disabled = await app.locator("#extgo").is_disabled()
            await app.screenshot(path=str(RUN / "1_risks.png"))
            out = api("POST", "/api/extension", {})
            check(f"1a without the extension the app says '{await label.inner_text()}'; setup is off until the risks are ticked",
                  disabled and "error" in out and not bridge.ACCEPTED.exists() and reg_value() == before)
            await app.check("#extrisk")
            await app.click("#extgo")
            await app.wait_for_selector("#ext-steps:not([hidden])")
            await app.screenshot(path=str(RUN / "1_steps.png"))
            check("1b after ticking, the steps show the folder and Chrome may start the bridge", bridge.registered()
                  and await app.locator("#extfolder").inner_text() == str(bridge.EXTENSION_DIR))

            # 2 the "user's" Chrome gets the extension
            chrome = await pw.chromium.launch_persistent_context(
                str(RUN / "users_chrome"), channel="chrome", headless=False, viewport=None,
                args=["--enable-unsafe-extension-debugging"], ignore_default_args=["--disable-extensions"])
            mine = chrome.pages[0]
            await mine.goto(f"{base}/mine")
            cdp = await chrome.browser.new_browser_cdp_session()
            got = await cdp.send("Extensions.loadUnpacked", {"path": str(bridge.EXTENSION_DIR)})
            st = await until(bridge.status, 30)
            await app.wait_for_function("document.getElementById('browserlabel').textContent.includes('extension')", timeout=10000)
            check(f"2 the extension connected ({st and st['browser']}) and the app says '{await label.inner_text()}'",
                  st and got["id"] == bridge.EXTENSION_ID)
            sw = next((w for w in chrome.service_workers if bridge.EXTENSION_ID in w.url), None) \
                or await chrome.wait_for_event("serviceworker", timeout=5000)

            async def tabs():
                return await sw.evaluate("""async()=>{const g=await chrome.tabGroups.query({});
                    return (await chrome.tabs.query({})).map(t=>({url:t.url,active:t.active,
                    group:(g.find(x=>x.id===t.groupId)||{}).title||''}))}""")

            # 3 work in a background tab
            nav = await call(s, "browser_navigate", url=f"{base}/form")
            await call(s, "browser_type", ref=await ref(s, "Message", action="type"), text="hello")
            await call(s, "browser_click", ref=await ref(s, "Press me"))
            read = await call(s, "find_elements", target={"surface": "browser"}, keywords=["pressed", "Chopper is working"])
            text = json.dumps(read["data"]["results"])
            check("3a open, find, type and a real click work in the tab; Chopper's own badge is not in what it reads",
                  nav["ok"] and nav["data"]["browser"] == "extension" and "pressed true" in text and "is working" not in text)
            t = await tabs()
            check(f"3b the tab is in the Chopper group, the user's tab stays in front ({t})",
                  [x["group"] for x in t if x["url"].endswith("/form")] == ["Chopper"]
                  and next(x for x in t if x["url"].endswith("/mine")) == {"url": f"{base}/mine", "active": True, "group": ""})

            # N a link that opens a new tab: it opens in Chopper's tab, the user stays on theirs
            before_n, got = len(await tabs()), []
            for name in ("New tab link", "Without opener", "Script tab", "Later tab"):
                await call(s, "browser_navigate", url=f"{base}/links")
                await call(s, "browser_click", ref=await ref(s, name))
                seen = await call(s, "browser_wait", text="final page", timeout_s=8)
                t = await tabs()
                got.append(seen["ok"] and len(t) == before_n and next(x["active"] for x in t if x["url"].endswith("/mine")))
            check(f"N1 a new-tab link goes on in Chopper's tab, no tab is left over, the user's tab stays in front ({got})", all(got))
            await call(s, "browser_navigate", url=f"{base}/links")
            await sw.evaluate("""async u=>{const t=(await chrome.tabs.query({})).find(t=>t.url.endsWith('/links'));
                await chrome.tabs.create({url:u,openerTabId:t.id,active:false});}""", f"{base}/end")
            await asyncio.sleep(1.5)
            t = await tabs()
            check("N2 a new tab the user opens from Chopper's page is left alone", len(t) == before_n + 1
                  and any(x["url"].endswith("/links") for x in t))
            await sw.evaluate("async()=>chrome.tabs.remove((await chrome.tabs.query({})).find(t=>t.url.endsWith('/end')).id)")
            await call(s, "browser_navigate", url=f"{base}/form")
            await call(s, "browser_type", ref=await ref(s, "Message", action="type"), text="hello")

            # M the user has Chrome minimized: it stays so, and nothing takes the screen from what they are doing
            async def window(js=""):
                return await sw.evaluate("async()=>{for(const w of await chrome.windows.getAll()){" + js + "}"
                                         "return (await chrome.windows.getAll()).map(w=>w.state).join()}")
            await window("await chrome.windows.update(w.id,{state:'minimized'});")
            await asyncio.sleep(1)
            chrome_front, stop, t0 = [], threading.Event(), time.monotonic()

            def watch():
                while not stop.wait(0.005):
                    h = win32gui.GetForegroundWindow()
                    if h and win32gui.GetClassName(h).startswith("Chrome_WidgetWin") and "Google Chrome" in win32gui.GetWindowText(h) \
                            and any(k in win32gui.GetWindowText(h) for k in ("mine", "form", "about:blank")):
                        chrome_front.append((round(time.monotonic() - t0, 2), win32gui.GetWindowText(h)))
            threading.Thread(target=watch, daemon=True).start()
            nav = await call(s, "browser_navigate", url=f"{base}/form", window="low")
            out = await call(s, "browser_click", ref=await ref(s, "Press me", "low"), window="low")
            await asyncio.sleep(1)
            stop.set()
            state = await window()
            up = surface._run("low", lambda w: surface.ok({"s": surface._set_window(w.page, "normal")}))
            shown = await window()
            surface._run("low", lambda w: surface.ok({"s": surface._set_window(w.page, "minimized")}))
            check(f"M a minimized Chrome stays minimized and never comes to the front while Chopper works in it; Show brings it "
                  f"up, putting away minimizes it again ({state}, {len(chrome_front)}, {shown}, {await window()})",
                  nav["ok"] and out["ok"] and set(state.split(",")) == {"minimized"} and not chrome_front and up["ok"]
                  and shown.split(",").count("normal") == 1 and await window() == state)
            print("  Chrome in front:", chrome_front[:1], chrome_front[-1:], "windows:", await sw.evaluate(
                "async()=>(await chrome.windows.getAll({populate:true})).map(w=>[w.state,w.type,w.tabs.map(t=>t.url)])"))
            await call(s, "browser_close", window="low")
            await window("await chrome.windows.update(w.id,{state:'normal'});")

            # 4 approvals
            out = await call(s, "browser_click", ref=await ref(s, "Go"))
            tid = out["error"]["details"]["task_id"]
            await asyncio.sleep(1)
            held = not SENT
            await app.wait_for_selector(".card.needs .task", timeout=10000)
            await app.click("#chromemode")
            await app.screenshot(path=str(RUN / "4_held.png"))
            await app.click(".card.needs .task button:text('Approve')")
            done = (await call(s, "wait_for_user_tasks", task_ids=[tid], timeout_s=15))["data"]["tasks"][0]
            check(f"4a the send button waits, Approve in the app sends it once ({SENT})",
                  held and done["state"] == "approved" and SENT == ["m=hello"])
            SENT.clear()
            await call(s, "browser_navigate", url=f"{base}/sneaky")
            await call(s, "browser_click", ref=await ref(s, "Next"))
            await asyncio.sleep(1.5)
            reviews = [x for x in api("GET", "/api/tasks")["tasks"] if x["kind"] == "review"]
            check(f"4b a form the page sends by itself is blocked ({SENT}, {len(reviews)} review)", not SENT and len(reviews) == 1)
            for x in reviews:
                api("POST", "/api/tasks/decide", {"id": x["id"], "decision": "show"})
            shown = await until(lambda: surface._run("main", lambda w: surface.ok(
                {"s": surface._set_window(w.page, "normal")})) and True)
            front = next(x for x in await tabs() if x["group"] == "Chopper")["active"]  # it shows Chrome's "blocked" page
            for x in reviews:
                api("POST", "/api/tasks/decide", {"id": x["id"], "decision": "done"})
            surface._run("main", lambda w: surface.ok({"s": surface._set_window(w.page, "minimized")}))
            await asyncio.sleep(1.5)
            back = next(x for x in await tabs() if x["url"].endswith("/mine"))["active"]
            check("4c showing a window brings its tab up; putting it away returns to the user's tab", shown and front and back)

            # 5 waiting
            await call(s, "browser_navigate", url=f"{base}/slow", window="second")
            w1 = await call(s, "browser_wait", text="Loading", gone=True, window="second")
            w2 = await call(s, "browser_wait", window="second")
            seen = surface._run("second", lambda w: surface.ok({"t": w.page.inner_text("#a")}))["data"]["t"]
            w3 = await call(s, "browser_wait", text="never there", timeout_s=2, window="second")
            check(f"5 browser_wait: text gone, a streamed answer finished ({seen[-6:]}), a missing text times out",
                  w1["ok"] and w2["ok"] and seen.endswith("word12") and w3["error"]["code"] == "TIMEOUT")
            t = await tabs()
            check("6 two Chopper windows are two tabs in one group", sum(x["group"] == "Chopper" for x in t) == 2)

            # 7 limits
            url = bridge.endpoint("9_x")
            def limits(w):
                c = w.context.new_cdp_session(w.page)
                said = []
                for m, p in (("Network.getAllCookies", {}), ("Network.getCookies", {"urls": [base]}), ("Storage.getCookies", {}),
                             ("Target.createTarget", {"url": "about:blank"})):
                    try:
                        c.send(m, p)
                        said.append(m)
                    except Exception:
                        pass
                return surface.ok({"pages": len(w.context.pages), "cookies": len(w.context.cookies()), "allowed": said})
            lim = surface._run("main", limits)["data"]
            info = json.loads(bridge.INFO.read_text())
            check(f"7 no secret or a web page's Origin: refused; other tabs and cookies out of reach ({lim})",
                  await refused(url.replace(info["token"], "wrong")) and await refused(url, origin="https://example.com")
                  and lim == {"pages": 1, "cookies": 0, "allowed": []})

            # 8 the live view, and a Chop recorded here
            await until(lambda: [w for w in api("GET", "/api/browser")["windows"] if w["extension"]])
            await asyncio.sleep(2)
            await app.screenshot(path=str(RUN / "8_live.png"))
            live = await app.locator(".card .wins, .card").all_inner_texts()
            check("8 the app streams the tab and names it as the user's Chrome", any("your Chrome (extension)" in x for x in live))
            await call(s, "browser_close", window="second")
            await call(s, "record_start", slug="press", title="type and press", params={"msg": "hi"})
            await call(s, "browser_navigate", url=f"{base}/form", window="rec")
            await call(s, "browser_type", ref=await ref(s, "Message", "rec", "type"), text="hi", window="rec")
            await call(s, "browser_click", ref=await ref(s, "Press me", "rec"), window="rec")
            await call(s, "browser_wait", text="pressed true", window="rec")
            await call(s, "browser_close", window="rec")
            await call(s, "record_stop")
            r = await call(s, "replay", slug="press", params={"msg": "again"})
            check("9 a Chop recorded through the extension replays through it", r["ok"] and r["data"]["state"] == "completed")

            # T teach in the user's own Chrome: the "user" acts in it directly, Chopper only watches through the extension
            async def teach_page():
                await asyncio.to_thread(api, "POST", "/api/teach", {"action": "start", "url": f"{base}/teach"})
                return await until(lambda: next((p for p in chrome.pages if p.url.endswith("/teach")), None))

            p = await teach_page()
            front = next(x for x in await tabs() if x["url"].endswith("/teach"))
            await p.click("#c")
            await p.keyboard.type("Asha")
            await p.click("#p")
            await p.keyboard.type("not-a-secret")
            await mine.evaluate("document.title='mine 2'")
            await p.click("text=Add")
            await until(lambda: len(api("GET", "/api/teach")["steps"]) >= 3)
            await app.click("#nav-teach")
            await app.wait_for_function("document.getElementById('teachstate').textContent.includes('your Chrome')")
            await app.screenshot(path=str(RUN / "T_teach.png"))
            await p.screenshot(path=str(RUN / "T_tab.png"))
            t = api("POST", "/api/teach", {"action": "stop"})
            steps = [(x["tool"], x["label"], x["text"]) for x in t["steps"]]
            check(f"T1 Teach opens a tab in the user's Chrome, in front, and records what they do, not the password ({steps})",
                  front["active"] and front["group"] == "Chopper" and [x[0] for x in steps]
                  == ["browser_navigate", "browser_type", "browser_click"] and steps[1][1:] == ('textbox "Customer"', "Asha")
                  and steps[2][1] == 'button "Add"' and "not-a-secret" not in json.dumps(t) and ORDERS == ["/order?c=Asha"])
            saved = api("POST", "/api/teach", {"action": "save", "slug": "taught", "title": "", "params": {"1": "customer"}})
            r = await call(s, "replay", slug="taught", params={"customer": "Ravi"})
            check(f"T2 the taught Chop replays through the extension with a new value ({ORDERS})", saved["ok"] and r["ok"]
                  and ORDERS == ["/order?c=Asha", "/order?c=Ravi"])
            p = await teach_page()
            await p.click("text=Add")
            await p.close()
            ended = await until(lambda: not api("GET", "/api/teach")["active"], 8)
            t = api("GET", "/api/teach")
            check(f"T3 closing the tab ends teaching and keeps the steps, the last click too ({[x['label'] for x in t['steps']]}, "
                  f"{t['notes']})", ended and [x["tool"] for x in t["steps"]] == ["browser_navigate", "browser_click"] and t["notes"])
            api("POST", "/api/teach", {"action": "discard"})

            # 10 Stop in the extension's menu, then the user closes a tab
            await call(s, "browser_navigate", url=f"{base}/form")
            pop = await chrome.new_page()
            await pop.goto(f"chrome-extension://{bridge.EXTENSION_ID}/popup.html")
            await pop.wait_for_selector("#tabs button")
            await pop.screenshot(path=str(RUN / "10_popup.png"))
            await pop.click("#tabs button")
            await asyncio.sleep(1)
            await pop.close()
            out = await call(s, "find_elements", target={"surface": "browser"}, keywords=["Message"])
            left = [x for x in await tabs() if x["url"].endswith("/form")]
            check("10a Stop: the agent is told, the tab stays with the user",
                  not out["ok"] and "closed or stopped" in out["error"]["message"] and len(left) == 1)
            nav = await call(s, "browser_navigate", url=f"{base}/slow")
            await sw.evaluate("async()=>{for(const t of await chrome.tabs.query({url:'*://*/slow'}))await chrome.tabs.remove(t.id)}")
            await asyncio.sleep(1)
            out = await call(s, "browser_click", ref="e1")
            check("10b a tab the user closed is not opened again by itself", nav["ok"] and not out["ok"]
                  and "closed or stopped" in out["error"]["message"])
            page = next(p for p in chrome.pages if p.url.endswith("/form"))
            await page.bring_to_front()
            await page.screenshot(path=str(RUN / "10_released_tab.png"))

            # 10c the job is done: the tab stays until the user answers, then closes; the next job is not told about it
            from chopper.core.settings import screens_settings
            screens_settings().handover = True
            await call(s, "browser_navigate", url=f"{base}/form", window="job")
            before_n = len([x for x in await tabs() if x["url"].endswith("/form")])
            fin = await call(s, "finish_job")
            ask = await until(lambda: next((t for t in api("GET", "/api/tasks")["tasks"] if t["kind"] == "close_windows"), None), 10)
            kept = len([x for x in await tabs() if x["url"].endswith("/form")])
            api("POST", "/api/tasks/decide", {"id": ask["id"], "decision": "approve"})
            for _ in range(20):
                now = len([x for x in await tabs() if x["url"].endswith("/form")])
                if now < kept:
                    break
                await asyncio.sleep(0.5)
            nav = await call(s, "browser_navigate", url=f"{base}/slow", window="job")
            screens_settings().handover = False
            check(f"10c a finished job's tab closes on the user's answer, and the next job starts normally ({before_n} {kept} {now})",
                  fin["ok"] and kept == before_n and now == kept - 1 and nav["ok"])
            await call(s, "browser_close", window="job")

            # 11 back to the separate Chrome
            await call(s, "browser_navigate", url=f"{base}/form")
            await app.click("#chromemode")
            await app.click("#ext-on [data-extoff]")
            await app.click("dialog.ask button:has-text('Turn off')")
            gone = await until(lambda: bridge.status() is None and not bridge.INFO.exists(), 15)
            check("11a Turn off: the bridge ended, Chrome can no longer start it",
                  gone and not bridge.registered() and not bridge.ACCEPTED.exists())
            await asyncio.sleep(1)
            nav = await call(s, "browser_navigate", url=f"{base}/form")
            if not nav["ok"]:
                nav = await call(s, "browser_navigate", url=f"{base}/form")
            r = await call(s, "replay", slug="press", params={"msg": "fallback"})
            await asyncio.sleep(3)
            check(f"11b then the separate Chrome does the work, the same Chop replays in it, the app says '{await label.inner_text()}'",
                  nav["ok"] and nav["data"]["browser"] == "chopper" and r["ok"] and r["data"]["state"] == "completed"
                  and "separate" in await label.inner_text())
            await chrome.close()
            await head.close()
    finally:
        surface.shutdown()
        bridge.disable()
        if before:
            subprocess.run(["reg", "add", bridge._REG[0], "/ve", "/t", "REG_SZ", "/d", before, "/f"], capture_output=True)
        viewer.terminate()
        srv.shutdown()
    check("12 the registry is as before", reg_value() == before)
    print(f"{sum(c for _, c in CHECKS)}/{len(CHECKS)}  {RUN}")
    sys.exit(not all(c for _, c in CHECKS))


asyncio.run(main())
