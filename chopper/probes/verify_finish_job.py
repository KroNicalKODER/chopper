"""The end of a job: the agent offers it as a Chop, the user saves it or not, and closes its windows, in the page's own dialogs.

MCP tool layer, scratch DB, logs and browser profile, real minimized Chromium windows, the test app on hidden desktops, a local
page, the Chopper app as a subprocess with its buttons clicked by a headless page.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_finish_job.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(os.environ["PROBE_RUN"]) if "--child" in sys.argv else Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_finish_job")
RUN.mkdir(parents=True, exist_ok=True)
os.environ["PROBE_RUN"] = str(RUN)
PORT = 8816
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true",
                  CHOPPER_BROWSER_EXTENSION="false", CHOPPER_BROWSER_MODE="chromium", CHOPPER_VAULT_DB=str(RUN / "vault.db"),
                  CHOPPER_BROWSER_PROFILE_DIR=str(RUN / "profile"), CHOPPER_GUARD_ENABLED="false",
                  CHOPPER_SCREENS_HANDOVER="true", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))
from playwright.async_api import async_playwright  # noqa: E402

from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

FORM = [sys.executable, "-m", "chopper.testapp"]
PAGE = "<title>notes</title><h1>Notes</h1><label>Note <input oninput=\"document.title='notes '+this.value\"></label>"
CHECKS: list[tuple[str, bool]] = []
POPUP = Path(__file__).resolve().parents[1] / "src/chopper/extension/popup.html"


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
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:260], flush=True)
    return out


def ref(out):
    return out["data"]["results"][0]["matches"][0]["ref"]


async def job(s, base, value, window):
    """One form field on a hidden desktop, one field on a page."""
    sess = (await call(s, "start_session"))["data"]
    win = (await call(s, "launch_app", session_id=sess["session_id"], argv=FORM))["data"]["window"]
    at = {"surface": "desktop", "session_id": sess["session_id"], "hwnd": win["hwnd"]}
    r = ref(await call(s, "find_elements", target=at, keywords=["Customer name"]))
    await call(s, "set_value", session_id=sess["session_id"], hwnd=win["hwnd"], query={"ref": r}, value=value)
    await call(s, "browser_navigate", url=base, window=window)
    r = ref(await call(s, "find_elements", target={"surface": "browser", "window": window}, keywords=["Note"]))
    await call(s, "browser_type", ref=r, text=value, window=window)
    return sess["desktop"]


def chops():
    try:
        with sqlite3.connect(RUN / "chopper.db") as con:
            return dict(con.execute("SELECT slug, title FROM chop"))
    except sqlite3.OperationalError:
        return {}


async def until(cond, timeout=25):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        await asyncio.sleep(0.25)
    return False


def desktops():
    import win32service
    return win32service.GetProcessWindowStation().EnumDesktops()


def close_desktop(name):
    import win32event

    from chopper.surfaces.desktop.protocol import close_event_name
    win32event.SetEvent(win32event.OpenEvent(win32event.EVENT_MODIFY_STATE, False, close_event_name(name)))


def pages():
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", int(surface._port_alive()), timeout=5)
    c.request("GET", "/json/list")
    return [t["title"] for t in json.loads(c.getresponse().read()) if t["type"] == "page"]


async def child_job(base):
    """An agent process that does a job, offers it and is gone before the user answers."""
    sys.path.insert(0, str(Path(__file__).parent))
    s = build_server()
    desk = await job(s, base, "Order 7", "gone")
    out = await call(s, "finish_job", save_as="from-gone", title="Job of a gone agent")
    print("CHILD " + json.dumps({"desktop": desk, "ok": out["ok"]}), flush=True)
    os._exit(0)


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}/"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    native: list[str] = []
    made: list[str] = []
    try:
        async with async_playwright() as pw:
            head = await pw.chromium.launch()
            app = await head.new_page(viewport={"width": 1500, "height": 950})
            app.on("dialog", lambda d: (native.append(d.message), asyncio.ensure_future(d.dismiss())))
            app.on("pageerror", lambda e: native.append(str(e)))
            for _ in range(60):
                try:
                    await app.goto(f"http://127.0.0.1:{PORT}/")
                    break
                except Exception:
                    await asyncio.sleep(0.5)
            dlg = app.locator("dialog.ask")

            def button(name):
                return dlg.get_by_role("button", name=name)

            # 1 offer, save, close all
            desk = await job(s, base, "Order 42", "a")
            made.append(desk)
            await call(s, "browser_navigate", url=base + "two", window="a")
            steps = (await call(s, "job_steps"))["data"]["steps"]
            detour = [x["key"] for x in steps if x["action"] == "browser_navigate"][-1]
            bad = await call(s, "finish_job", save_as="Bad Name", title="x")
            unused = await call(s, "finish_job", save_as="order-note", title="x", params={"order": "never typed"})
            live = await call(s, "list_sessions")
            check("1 a wrong offer is refused and nothing is ended", not bad["ok"] and not unused["ok"] and live["data"]["sessions"])
            done = await call(s, "finish_job", save_as="order-note", title="Note an order", params={"order": "Order 42"},
                              leave_out=[detour])
            await dlg.wait_for(timeout=15000)
            await dlg.locator("summary").click()
            await app.screenshot(path=str(RUN / "1_save.png"))
            text = await dlg.inner_text()
            await app.keyboard.press("Enter") if await app.evaluate("document.activeElement.tagName") == "DIALOG" else None
            check("2 the user is asked: name, steps, inputs; nothing is saved before the click", done["ok"] and "as a Chop" in text
                  and "You can change each time: order" in text and "Customer name" in text and text.count("navigate") == 1
                  and not chops() and await dlg.count() == 1)
            await dlg.locator("input").fill("My order note")
            await button("Save as a Chop").click()
            saved = await until(lambda: chops() == {"order-note": "My order note"})
            await button("Close all 2").wait_for(timeout=20000)
            await app.screenshot(path=str(RUN / "2_close.png"))
            check("3 Save keeps it under the user's name, then the windows are asked about", saved)
            await button("Close all 2").click()
            check("4 Close all: the hidden desktop and the browser window are gone",
                  await until(lambda: desk not in desktops() and not [t for t in pages() if t.startswith("notes")]), pages())
            r = await call(s, "replay", slug="order-note", params={"order": "Order 99"})
            check("5 the saved job runs again with another value, 0 model calls", r["ok"] and r["data"]["state"] == "completed",
                  r["data"] and r["data"].get("state"))
            blocked = await call(s, "finish_job", save_as="copy-of-it", title="x")
            check("6 a job that ran a Chop is not offered as one", not blocked["ok"] and "replay" in blocked["error"]["message"])
            await call(s, "finish_job")
            await asyncio.sleep(3)
            if await dlg.count():  # the replay's own windows, if it left any
                await button("Close").first.click()

            # 2 only the windows: Esc puts it off, "No" lists every open window
            desk = await job(s, base, "Order 43", "b")
            made.append(desk)
            await call(s, "finish_job")
            await button("Close all 2").wait_for(timeout=20000)
            asked = await dlg.inner_text()
            await app.keyboard.press("Escape")
            await app.click("#taskcount")
            await app.locator("#otherlist").get_by_role("button", name="Answer").click(timeout=10000)
            check("7 no offer: only the windows; Esc leaves the question in Tasks for you", "Chop?" not in asked and await dlg.count() == 1)
            await button("No, let me choose").click()
            rows = dlg.locator("li.win")
            await rows.filter(has_text="Browser: b").wait_for(timeout=15000)
            mine = await rows.filter(has_text="Chopper Order Form").count()
            await app.screenshot(path=str(RUN / "3_choose.png"))
            await rows.filter(has_text="Browser: b").get_by_role("button").click()
            closed = await until(lambda: not [t for t in pages() if t.startswith("notes")])
            await button("Done").click()
            check("8 No: every open window is listed, one is closed there, the other stays", mine and closed and desk in desktops(), f"{mine} {closed} {pages()}")

            # 3 the x of a screen asks in a dialog too
            await app.locator(".card", has_text=desk).locator("button.close").click()  # the user's own screens are listed too
            await button("Close it").click()
            check("9 a screen's x asks in the same dialog", await until(lambda: desk not in desktops()))

            # 4 the agent's process is gone; Don't save
            out = await asyncio.to_thread(subprocess.run, [sys.executable, __file__, "--child", base], capture_output=True, text=True,
                                          env=os.environ.copy(), timeout=150)
            (RUN / "child.log").write_text(out.stdout + out.stderr, encoding="utf-8")
            info = json.loads(next(x for x in out.stdout.splitlines() if x.startswith("CHILD "))[6:])
            made.append(info["desktop"])
            await button("Don't save").wait_for(timeout=20000)
            await button("Don't save").click()
            await button("Close all 2").wait_for(timeout=25000)
            await button("Close all 2").click()
            check("10 the agent has gone: both answers still work; Don't save keeps nothing",
                  await until(lambda: info["desktop"] not in desktops()) and set(chops()) == {"order-note"}
                  and not list((RUN / "logs" / "offers").glob("*.json")))
            check("11 no browser alert and no page error", not native, native)

            # 5 the extension's menu says what is missing
            pop = await head.new_page(viewport={"width": 330, "height": 330})
            await pop.add_init_script("window.chrome={runtime:{sendMessage:async()=>({connected:false,tabs:[],"
                                      "error:'Specified native messaging host not found.'})}}")
            await pop.goto(POPUP.as_uri())
            await pop.wait_for_selector("#setup:not([hidden])")
            text = await pop.inner_text("body")
            await pop.screenshot(path=str(RUN / "4_popup.png"))
            check("12 the extension's menu names the missing step", "One step is missing" in text and "Set up the extension" in text)
            await head.close()
        with sqlite3.connect(RUN / "chopper.db") as con:
            kinds = [k for (k,) in con.execute("SELECT kind FROM audit_event")]
        check("13 both answers about saving are in the audit log", kinds.count("job_saved_as_chop") == 1 and kinds.count("job_not_saved") == 1)
    finally:
        from chopper.surfaces.desktop import session
        viewer.terminate()  # first: one left behind would answer the next run's page
        surface.shutdown()
        session.end_all_sessions()
        for d in set(made + session.HANDED) & set(desktops()):
            close_desktop(d)
        srv.shutdown()
    print(f"{sum(ok for _, ok in CHECKS)}/{len(CHECKS)} artifacts: {RUN}")
    sys.exit(0 if len(CHECKS) == 13 and all(ok for _, ok in CHECKS) else 1)


asyncio.run(child_job(sys.argv[2]) if "--child" in sys.argv else main())
