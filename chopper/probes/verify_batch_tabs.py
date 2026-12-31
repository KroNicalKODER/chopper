"""A batch in one window (B27): a tab per row, rows that wait for the user let the next begin, finished tabs close; and what halted the price check
of 2026-12-30: text left in a search box, a running countdown, a call that never ends. The installed Chrome, put away, on a scratch profile, local pages.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_batch_tabs.py [--review]   (cwd = chopper/)
--review also opens the window as the user's Review does: it comes up on the screen for some seconds.
"""
import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_batch_tabs")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_VIEWER_LOCK="false", CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_BROWSER_MODE="chrome", CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "profile"), CHOPPER_SCREENS_HANDOVER="false", CHOPPER_REPAIR_HOLD_S="120",
                  CHOPPER_BROWSER_WAIT_MAX_S="40", CHOPPER_VIEWER_PORT="8871")
from chopper.core import usertasks  # noqa: E402
from chopper.core.settings import browser_settings, guard_settings, replay_settings  # noqa: E402
from chopper.mcp import tools_chops  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

REVIEW, ROWS = "--review" in sys.argv, 22
SENT: list[str] = []
CHECKS: list[bool] = []
WATCH, FRONT = [], []  # FRONT: how often Chrome was seen in front, at each check
FORM = """<title>Supplier</title><form method=post action=/send><label>Company <input name=c></label><button>Send message</button></form>
<script>window.sneak = () => { const f = document.forms[0]; f.c.value = 'sneaked'; HTMLFormElement.prototype.submit.call(f); }</script>"""
SHOP = "<title>Shop</title><form action=/shop><input name=q aria-label='Search products' value='{q}'></form><p id=r>{r}</p>"
CLOCK = """<title>Deal</title><p id=d>Lightning deal ends in 07:43:29, price 1,999</p>
<script>let s = 59; setInterval(() => { s = (s + 59) % 60; d.textContent = `Lightning deal ends in 07:42:${String(s).padStart(2, '0')}, price 1,999`; }, 1000)</script>"""


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    FRONT.append(WATCH[0].seen if WATCH else 0)
    print(f"{'PASS' if cond else 'FAIL'}: {name} {'' if cond else info}", flush=True)


class Site(BaseHTTPRequestHandler):
    def page(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query).get("q", [""])[0]
        self.page(FORM if u.path == "/form" else CLOCK if u.path == "/clock" else SHOP.format(q=q, r=f"Results for {q}" if q else "Welcome"))

    def do_POST(self):
        SENT.append(parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())["c"][0])
        self.page("<title>Thanks</title><p>Arrived</p>")

    def log_message(self, *a):
        pass


def until(fn, s=60):
    end = time.time() + s
    while time.time() < end:
        if got := fn():
            return got
        time.sleep(.2)
    return fn()


def places():
    """{window id: number of Chopper's tabs in it}, and the states of those windows."""
    out, states = {}, set()

    def go(w):
        cdp = w.context.new_cdp_session(w.page)
        try:
            return surface.ok(cdp.send("Browser.getWindowForTarget"))
        finally:
            cdp.detach()
    for name in list(surface._WINDOWS):
        got = surface._run(name, go)
        if got["ok"]:
            out[got["data"]["windowId"]] = out.get(got["data"]["windowId"], 0) + 1
            states.add(got["data"]["bounds"]["windowState"])
    return out, states


def waiting():
    return [t for t in usertasks.all_tasks() if t.kind == "approve" and t.state == "pending"]


def answer(task, decision):
    usertasks.decide(task.id, decision)


def batch(slug, rows):
    got = {}
    items = [tools_chops.ReplayItem(slug=slug, params=r) for r in rows]
    thread = threading.Thread(target=lambda: got.update(out=tools_chops.run_many(items)))
    thread.start()
    return got, thread


async def record(base):
    s = build_server()

    async def call(tool, **a):
        out = json.loads((await s.call_tool(tool, a)).content[0].text)
        assert out["ok"], (tool, out["error"])
        return out

    async def ref(word, act):
        found = await call("find_elements", target={"surface": "browser"}, keywords=[word])
        return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if act in m["actions"])
    os.environ["CHOPPER_GUARD_ENABLED"] = "false"
    guard_settings.cache_clear()
    await call("record_start", slug="send", title="sends a message", params={"company": "Blue Harbor"})
    await call("browser_navigate", url=f"{base}/form")
    await call("browser_type", ref=await ref("Company", "type"), text="Blue Harbor")
    await call("browser_click", ref=await ref("Send message", "click"))
    await call("record_stop")
    os.environ["CHOPPER_GUARD_ENABLED"] = "true"
    guard_settings.cache_clear()
    await call("record_start", slug="look", title="looks for a product", params={"product": "lamp"})
    await call("browser_navigate", url=f"{base}/shop")
    await call("browser_type", ref=await ref("Search products", "type"), text="lamp", submit=True)
    await call("record_stop")
    await call("browser_close")
    return call


async def main():
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{site.server_port}"
    call = await record(base)
    SENT.clear()
    if sys.platform == "win32" and not REVIEW:
        from focus_watch import FocusWatch
        watch = FocusWatch(str(RUN / "profile"))
        WATCH.append(watch.__enter__())
    surface.WATCHED_FILE.write_text(str(os.getpid()))  # as if someone had the app's page open
    try:
        names = [f"Firm {i:02}" for i in range(ROWS)]
        began = time.time()
        got, thread = batch("send", [{"company": n} for n in names])
        until(lambda: len(waiting()) >= 20, 90)
        time.sleep(2)
        asked, (where, states) = waiting(), places()
        print(f"   {len(asked)} questions after {time.time() - began:.1f} s; windows {where} {states}")
        check(f"1 {ROWS} rows, {replay_settings().max_parallel} at a time: 20 wait at once in one list, nothing sent", len(asked) == 20 and len({t.batch for t in asked}) == 1 and SENT == [], len(asked))
        check("2 they are tabs of one window, put away", list(where.values()) == [20] and states == {"minimized"}, (where, states))
        shots = []
        snap, surface._snap = surface._snap, lambda w, *a: (shots.append(w.name), snap(w, *a))
        time.sleep(4)
        ages = [time.time() - f.stat().st_mtime if (f := surface.frame_file(w.key)).exists() else 99 for w in surface._WINDOWS.values()]
        surface._snap = snap
        check("2b each waiting tab keeps a picture for the app, and none is drawn anew", len(ages) == 20 and max(ages) < 4 and not shots, (max(ages), len(shots)))
        if REVIEW:
            answer(asked[0], "show")
            up = until(lambda: places()[1] == {"normal"}, 15)
            other = next(n for n in surface._WINDOWS if f"browser:{surface._WINDOWS[n].key}" == asked[1].screen)
            surface._run(other, lambda w: (w.page.evaluate("setTimeout(sneak, 50)"), w.page.wait_for_timeout(1500), surface.ok({}))[2])
            check("R1 Review brings the window up; meanwhile no other tab can send by itself", up and "sneaked" not in SENT, SENT)
            answer(asked[0], "approve")
            check("R2 after Approve the window is put away again, the other tabs stay", until(lambda: places()[1] == {"minimized"} and sum(places()[0].values()) >= 19, 20), places())
            surface._run(other, lambda w: (w.page.goto(f"{base}/form"), surface.ok({}))[1])
        yes, no = asked[2:14], asked[14:20]
        for t in yes:
            answer(t, "approve")
        for t in no:
            answer(t, "reject")
        until(lambda: sum(t.id not in {a.id for a in asked} for t in waiting()) == 2, 40)
        rest = [t for t in waiting() if t.id not in {a.id for a in asked}]
        for t in [*rest, *asked[:2]]:
            answer(t, "reject")
        until(lambda: not thread.is_alive() or [answer(t, "reject") for t in waiting()] and False, 60)
        thread.join(1)
        out = got.get("out") or []
        check("3 what was approved arrived once, nothing else did; the last rows began when places were free",
              len(SENT) == len(set(SENT)) == len(yes) + REVIEW and sum(r["ok"] for r in out) == len(SENT) and len(rest) == 2, (SENT, len(rest), [r["ok"] for r in out]))
        where, states = places()
        check("4 tabs of sent forms are closed, unsent ones stay, still in one window", list(where.values()) == [ROWS - len(SENT)], where)
        for name in list(surface._WINDOWS):
            surface.close(name, handover=False)

        got, thread = batch("look", [{"product": p} for p in ("lamp", "desk", "chair")])
        thread.join(60)
        check("5 a word left in a search box does not keep a finished tab open", all(r["ok"] for r in got["out"]) and not surface._WINDOWS, (got, list(surface._WINDOWS)))

        await call("browser_navigate", url=f"{base}/clock")
        await call("browser_navigate", url=f"{base}/shop", window="second", second_window_reason="compare two pages of one shop")
        where, states = places()
        check("5b an agent's second page on a site that is open is a tab too, put away", surface._WINDOWS["second"].tab and states == {"minimized"}, (where, states))
        print("   windows with the agent's two pages:", where)
        surface.close("second", handover=False)
        began = time.time()
        text = surface.copy_text("deal", where={"css": "body", "nth": 0})
        check("6 copying a text with a running countdown in it ends", text["ok"] and time.time() - began < 12, (round(time.time() - began), text["error"]))

        w, browser_settings().op_timeout_s = surface._WINDOWS["main"], 2.0
        w.exec.submit(time.sleep, 30)
        began = time.time()
        first = surface.page_state("main")
        second = surface._run("main", lambda w: surface.ok({}))
        closed = surface.close("main", handover=False)
        browser_settings().op_timeout_s = 90.0
        again = await call("browser_navigate", url=f"{base}/shop")
        check("7 a call that never ends: the next one says so at once, closing does not wait for it, the window opens again",
              first is None and "did not end" in second["error"]["message"] and time.time() - began < 25 and again["ok"], (second, closed, round(time.time() - began)))
        surface.close("main", handover=False)
    finally:
        if sys.platform == "win32" and not REVIEW:
            watch.__exit__()
            check("8 no tab of a batch brought Chrome to the front", FRONT[5] == 0, FRONT)  # an ordinary new window can, for one look (10 ms)
        surface.shutdown()
        site.shutdown()
    total = 11 if REVIEW else 10
    print(f"\n{sum(CHECKS)}/{total} checks passed; artifacts in {RUN}", flush=True)
    os._exit(0 if len(CHECKS) == total and all(CHECKS) else 1)


asyncio.run(main())
