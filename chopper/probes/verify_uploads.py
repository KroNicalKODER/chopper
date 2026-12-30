"""Files of every size reach the page whole, and "uploaded" is said only then (before: over 1 MB through the extension the
page got nothing and Chopper said "uploaded"; over 50 MB was refused in Chopper's own Chrome).

Local page, invented files, scratch profiles, no approvals. "ext": the real extension and bridge in Playwright's Chromium, whose
registry key is its own (a Google Chrome connected to Chopper is not touched); "own": Chopper's separate browser window.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_uploads.py ext|own   (cwd = chopper/)
"""
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EXT = sys.argv[1:] == ["ext"]
RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime(f"%Y%m%d_%H%M%S_verify_uploads_{'ext' if EXT else 'own'}")
(RUN / "up").mkdir(parents=True)
os.environ.update(CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_MODE="chrome",
                  CHOPPER_BROWSER_EXTENSION=str(EXT).lower(), CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "own"),
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_SCREENS_HANDOVER="false", CHOPPER_PROFILE_UPLOADS_DIR=str(RUN / "up"))

from playwright.async_api import async_playwright  # noqa: E402

from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import bridge, surface  # noqa: E402

bridge._REG = (rf"HKCU\Software\Chromium\NativeMessagingHosts\{bridge.HOST_NAME}",)
PAGE = b"""<!doctype html><title>up</title><label>Direct <input type=file id=d></label><button id=a>Media</button><button id=b>Late picker</button>
<input type=file id=f hidden><p id=out>nothing yet</p><script>
const got = async i => { const f = i.files[0], h = await crypto.subtle.digest('SHA-256', await f.arrayBuffer());
  out.textContent = 'got ' + f.name + ' ' + f.size + ' ' + f.type + ' ' + [...new Uint8Array(h)].map(x => x.toString(16).padStart(2, '0')).join('').slice(0, 16);
  fetch('/got?' + encodeURIComponent(out.textContent)); i.value = ''; };  // empties itself like many sites do
d.onchange = () => got(d); f.onchange = () => got(f); a.onclick = () => f.click();
b.onclick = () => setTimeout(() => { const i = document.createElement('input'); i.type = 'file'; i.onchange = () => got(i); i.click(); }, 300);
</script>"""
GOT: list[str] = []
CHECKS: list[bool] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/got?"):
            from urllib.parse import unquote
            GOT.append(unquote(self.path[5:]))
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/"
    s = build_server()

    async def call(name, **args):
        return json.loads((await s.call_tool(name, args)).content[0].text)

    async def give(button, file):
        GOT.clear()
        await call("browser_navigate", url=url)
        found = await call("find_elements", target={"surface": "browser"}, keywords=[button])
        t = time.monotonic()
        out = await call("browser_upload", ref=found["data"]["results"][0]["matches"][0]["ref"], file=file.name)
        took = time.monotonic() - t
        for _ in range(40):
            if GOT or not out["ok"]:
                break
            await asyncio.sleep(0.1)
        return out, took, GOT[-1] if GOT else ""

    files = {}
    for name, size in (("note.txt", 2_000), ("empty.txt", 0), ("two.bin", 2_000_000), ("clip.mp4", 60_000_000)):
        (RUN / "up" / name).write_bytes(os.urandom(size))
        files[name] = RUN / "up" / name
    want = lambda f: f"{f.stat().st_size} "  # noqa: E731
    same = lambda f, seen: seen.startswith(f"got {f.name} {want(f)}") and seen.endswith(hashlib.sha256(f.read_bytes()).hexdigest()[:16])  # noqa: E731
    pw = ctx = None
    try:
        if EXT:
            pw = await async_playwright().start()
            bridge.enable()
            ctx = await pw.chromium.launch_persistent_context(str(RUN / "users"), headless=False, viewport=None,
                                                              args=["--enable-unsafe-extension-debugging"], ignore_default_args=["--disable-extensions"])
            cdp = await ctx.browser.new_browser_cdp_session()
            await cdp.send("Extensions.loadUnpacked", {"path": str(bridge.EXTENSION_DIR)})
            for _ in range(60):
                if bridge.status():
                    break
                await asyncio.sleep(0.5)
        n = 0
        for button, name in (("Direct", "note.txt"), ("Media", "empty.txt"), ("Media", "two.bin"), ("Late picker", "two.bin"), ("Media", "clip.mp4")):
            n += 1
            out, took, seen = await give(button, files[name])
            check(f"{n} {name} through '{button}' arrives whole in {took:.1f} s ({seen or out['error']})", out["ok"] and same(files[name], seen))
        if EXT:
            surface._PIECE = 1_500_000  # more than Chrome takes in one message
            out, _, seen = await give("Media", files["two.bin"])
            check(f"6 a file that cannot be passed on is not called uploaded ({out['error'] and out['error']['message'][:90]})", not out["ok"] and not seen)
    finally:
        surface.shutdown()
        if EXT:
            bridge.disable()
            left = subprocess.run(["reg", "query", bridge._REG[0], "/ve"], capture_output=True).returncode == 0
            check("7 Chromium's registration is gone again", not left)
            if ctx:
                await ctx.close()
            await pw.stop()
        srv.shutdown()
    print(f"\n{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}", flush=True)
    os._exit(0 if CHECKS and all(CHECKS) else 1)


asyncio.run(main())
