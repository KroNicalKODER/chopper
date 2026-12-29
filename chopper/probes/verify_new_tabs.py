"""Links that open a new tab, and redirects (2026-12-25): the window goes on in the new tab and comes back when it closes.
Local pages. Two parts: private headless Chromium, and (--real) Chopper's own minimized Chrome on a scratch profile.
The user's own Chrome through the extension: verify_extension.py N.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_new_tabs.py [--real]   (cwd = chopper/)
"""
import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REAL = "--real" in sys.argv
RUN = Path(__file__).resolve().parents[2] / "artifacts" / (time.strftime("%Y%m%d_%H%M%S_verify_new_tabs") + ("_real" if REAL else ""))
RUN.mkdir(parents=True)
PROFILE = RUN / "chrome_profile"
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_ARTIFACTS_DIR=str(RUN / "files"),
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_BROWSER_EXTENSION="false", CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(PROFILE),
                  CHOPPER_BROWSER_MODE="chrome", CHOPPER_BROWSER_HEADLESS="false" if REAL else "true",
                  CHOPPER_BROWSER_PERSISTENT="true" if REAL else "false", CHOPPER_SCREENS_HANDOVER="true" if REAL else "false")

from chopper.core import privacy, usertasks  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

# Run as administrator, Chrome starts itself again without admin rights and forgets that it should start minimized, so it is in
# front for a moment (known gap, 30-windows-evidence.md). This keeps the count about new tabs, as in a normal session.
privacy.CHROME_ARGS = (*privacy.CHROME_ARGS, "--do-not-de-elevate")
PAGES = {
    "/start": ("<title>start</title><h1>Start page</h1><a href=/end target=_blank>Plain new tab</a><br>"
               "<a href=/slow target=_blank rel='noopener noreferrer'>Slow new tab</a><br><a href=/popup target=_blank>Opens a chooser</a><br>"
               "<a href=/r1>Server redirect</a><br><a href=/js>Script redirect</a><br><a href=/meta>Page refresh redirect</a><br>"
               "<a href=/r1 target=_blank>Redirect in a new tab</a><br><a href=/file.txt target=_blank>Get the file</a><br>"
               "<button onclick=\"window.open('/end')\">Script opens a tab</button>"
               "<button onclick=\"const n=window.open('','_blank');setTimeout(()=>{n.location.href='/deep'},900)\">Opens later</button>"
               "<button onclick=\"window.open('/small','x','width=400,height=300')\">Small window</button>"
               "<button onclick=\"const f=document.createElement('form');f.method='post';f.action='/sent';f.target='_blank';"
               "document.body.append(f);f.submit()\">Look around</button>"),
    "/end": "<title>end</title><p>final page</p><a href=/deep target=_blank>One deeper</a>",
    "/deep": "<title>deep</title><p>deepest page</p>",
    "/small": "<title>small</title><p>small page</p>",
    "/popup": "<title>chooser</title><button onclick='window.close()'>Pick this one</button>",
    "/js": "<script>setTimeout(()=>location.href='/end',700)</script>one moment",
    "/meta": "<meta http-equiv=refresh content='1;url=/end'>one moment",
}
SENT: list[str] = []
CHECKS: list[tuple[str, bool]] = []
B = {"surface": "browser"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/r1", "/r2"):  # the second hop goes to another host name
            self.send_response(302)
            self.send_header("Location", "/r2" if self.path == "/r1" else f"http://localhost:{self.server.server_port}/end")
            return self.end_headers()
        if self.path == "/slow":
            time.sleep(2)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        if self.path == "/file.txt":
            self.send_header("Content-Disposition", "attachment; filename=file.txt")
        self.end_headers()
        self.wfile.write(PAGES.get(self.path, "<title>end</title><p>final page</p>").encode())

    def do_POST(self):
        SENT.append(self.path)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


async def call(s, name, **args):
    return json.loads((await s.call_tool(name, args)).content[0].text)


async def ref(s, keyword):
    out = await call(s, "find_elements", target=B, keywords=[keyword])
    if not out["ok"]:
        raise SystemExit(f"find {keyword}: {out['error']}")
    found = out["data"]["results"]
    return found[0]["matches"][0]["ref"] if found else None


async def click(s, keyword):
    return await call(s, "browser_click", ref=await ref(s, keyword))


def tabs():
    w = surface._WINDOWS["main"]
    return w.exec.submit(lambda: (w.page.wait_for_timeout(200), [p.url.rsplit("/", 1)[-1] for p in w.context.pages])[1]).result(20)


def window_state():
    w = surface._WINDOWS["main"]

    def go():
        cdp = w.context.new_cdp_session(w.page)
        wid = cdp.send("Browser.getWindowForTarget")["windowId"]
        return cdp.send("Browser.getWindowBounds", {"windowId": wid})["bounds"]["windowState"]
    return w.exec.submit(go).result(20)


async def headless(s, base):
    out = await click(s, "Plain new tab")
    seen = await ref(s, "final page")
    check(f"1 a new-tab link: the window is in the new tab and reads it ({out['data']})",
          out["ok"] and out["data"]["url"] == f"{base}/end" and out["data"].get("new_tab") and seen)
    out = await click(s, "One deeper")
    check("2 and from there into one more", out["data"]["url"] == f"{base}/deep" and await ref(s, "deepest page"))
    n = len(tabs())
    nav = await call(s, "browser_navigate", url=f"{base}/start")
    check(f"3 a new address goes back to one tab ({n} -> {tabs()})", n == 3 and nav["ok"] and tabs() == ["start"])
    out = await click(s, "Slow new tab")
    check("4 a slow site, link without an opener", out["data"]["url"] == f"{base}/slow" and out["data"].get("new_tab"))
    await call(s, "browser_navigate", url=f"{base}/start")
    ok = []
    for name, url in (("Script opens a tab", "end"), ("Small window", "small"), ("Redirect in a new tab", "end")):
        out = await click(s, name)
        ok.append(out["data"]["url"].endswith("/" + url) and out["data"].get("new_tab"))
        await call(s, "browser_navigate", url=f"{base}/start")
    check(f"5 a tab opened by a script, a small window, and a redirect inside a new tab ({ok})", all(ok) and tabs() == ["start"])
    ok = []
    for name in ("Server redirect", "Script redirect", "Page refresh redirect"):
        await click(s, name)
        w = await call(s, "browser_wait", text="final page", timeout_s=8)
        ok.append(w["ok"] and "new_tab" not in w["data"])
        await call(s, "browser_navigate", url=f"{base}/start")
    check(f"6 redirects in the same tab end on the final page ({ok})", all(ok))
    a = await click(s, "Opens a chooser")
    b = await click(s, "Pick this one")
    check(f"7 a tab that closes itself: back on the page before ({b.get('data') or b.get('error')})", a["data"].get("new_tab") and b["ok"]
          and b["data"].get("tab_closed") and b["data"]["url"] == f"{base}/start" and await ref(s, "Start page"))
    out = await click(s, "Get the file")
    check(f"8 a download behind such a link still arrives ({out['data'].get('downloads')})", out["ok"] and out["data"].get("downloads")
          and out["data"]["url"] == f"{base}/start")
    await call(s, "record_start", slug="tabs", title="tabs")
    await call(s, "browser_navigate", url=f"{base}/start")
    await click(s, "Plain new tab")
    await click(s, "One deeper")
    await call(s, "browser_read_text", ref=await ref(s, "deepest page"))
    await call(s, "record_stop")
    r = [(await call(s, "replay", slug="tabs")) for _ in range(2)]
    check(f"9 recorded with two new tabs, it replays ({[x['ok'] and x['data']['state'] for x in r]})",
          all(x["ok"] and x["data"]["state"] == "completed" for x in r))
    await call(s, "browser_navigate", url=f"{base}/start")
    await click(s, "Look around")
    await asyncio.sleep(1)
    reviews = [t for t in usertasks.all_tasks() if t.kind == "review"]
    check(f"10 a form that a script sends into a new tab is held for the user, not sent ({SENT}, {len(reviews)} task)", not SENT and len(reviews) == 1)
    await call(s, "browser_close")


async def real(s, base):
    from focus_watch import FocusWatch  # Windows only, like this check

    with FocusWatch(str(PROFILE)) as focus:
        got = []
        for name, end in (("Plain new tab", "end"), ("Slow new tab", "slow"), ("Script opens a tab", "end"), ("Opens later", "deep"),
                          ("Small window", "small")):
            await call(s, "browser_navigate", url=f"{base}/start")
            out = await click(s, name)
            if name == "Opens later":
                await asyncio.sleep(1.5)
            w = surface._WINDOWS["main"]
            if name == "Opens later":
                await call(s, "browser_wait", text="deepest page", timeout_s=8)
            here = (await call(s, "browser_windows"))["data"]["windows"][0]["url"]
            first = w.exec.submit(lambda: w.before[0].url if w.before else "").result(20)
            got.append((here.endswith("/" + end), first == f"{base}/start", window_state()))
        await call(s, "browser_navigate", url=f"{base}/start")
        await click(s, "Get the file")
        got.append((True, tabs().count("start") == 1 and "file.txt" not in str(tabs()), window_state()))
        await call(s, "browser_navigate", url=f"{base}/start")
        await click(s, "Small window")
    check(f"R1 in Chopper's minimized Chrome: followed, the page before kept, still minimized, never in front ({got}, {focus.seen})",
          got == [(True, True, "minimized")] * 6 and focus.seen == 0)
    w = surface._WINDOWS["main"]
    frame = surface.frame_file(w.key)
    surface.WATCHED_FILE.parent.mkdir(parents=True, exist_ok=True)
    surface.WATCHED_FILE.touch()
    t = time.time()
    while time.time() - t < 10 and not (frame.exists() and frame.stat().st_mtime > t):
        await asyncio.sleep(0.2)
    (RUN / "card.jpg").write_bytes(frame.read_bytes())
    same = surface._read_meta(w.key)["target_id"] == w.exec.submit(lambda: surface._target_id(w.context, w.page)).result(20)
    check("R2 the card on the screen grid shows the new tab, and its x means that tab", same and frame.stat().st_mtime > t)
    key = w.key
    await call(s, "browser_close")  # hands the window over
    name = surface.adopt(key)
    left = surface._WINDOWS[name]
    urls = left.exec.submit(lambda: [p.url for p in left.context.pages if p.url.startswith("http")]).result(20)
    check(f"R3 handed over, the last tab stays and the one before is closed ({urls})", urls == [f"{base}/small"])
    surface.close(name, handover=False)


async def main():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    s = build_server()
    try:
        nav = await call(s, "browser_navigate", url=f"{base}/start")
        if not nav["ok"]:
            raise SystemExit(f"could not open the page: {nav['error']}")
        await (real if REAL else headless)(s, base)
    finally:
        for name in list(surface._WINDOWS):
            surface.close(name, handover=False)
        surface.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
