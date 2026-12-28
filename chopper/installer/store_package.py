"""What the Chrome Web Store wants for the extension, into build/store: chopper-extension-<version>.zip (without the manifest's "key",
which the store refuses) and the pictures, taken of the real extension in a scratch Chrome with an invented order page.
Run: .\\.venv\\Scripts\\python.exe installer\\store_package.py [--zip-only]   (cwd = chopper/; opens Chrome windows)
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTENSION, OUT = ROOT / "src" / "chopper" / "extension", ROOT / "build" / "store"
SCRATCH, PORT = Path(tempfile.mkdtemp(prefix="chopper-store-")), 8879
CSS = ("<style>body{margin:0;font:16px/1.5 system-ui;background:#f6f3ec;color:#22301f}header{background:#2f5d3a;color:#fff;padding:18px 48px;font-size:22px;"
       "font-weight:600}main{max-width:620px;margin:44px auto;background:#fff;border:1px solid #ddd6c8;border-radius:10px;padding:32px 40px}h1{margin:0 0 18px;"
       "font-size:26px}label{display:block;margin:0 0 16px;font-weight:600}input{display:block;box-sizing:border-box;width:100%;margin-top:5px;padding:10px;"
       "font:inherit;border:1px solid #b9b19f;border-radius:6px}button{background:#2f5d3a;color:#fff;border:0;border-radius:6px;padding:11px 22px;font:600 16px system-ui}</style>")
PAGE = (f"<!doctype html><meta charset=utf-8><title>Example Tea Shop</title>{CSS}<header>Example Tea Shop</header><main><h1>Your order</h1><form method=post>"
        "<label>Tea<input name=tea></label><label>Tins<input name=tins></label><label>Deliver to<input name=to></label><button>Place order</button></form></main>")
TILE = ("<!doctype html><meta charset=utf-8><style>body{margin:0;width:440px;height:280px;background:#0f1a2a;color:#e6edf5;font-family:'Segoe UI Variable Display',"
        "'Segoe UI';display:flex;flex-direction:column;justify-content:center;gap:16px;padding:0 40px;box-sizing:border-box}img{width:72px}"
        "b{font-size:40px;line-height:1}p{margin:0;font-size:20px;line-height:1.35;color:#c3cfdd}</style><img src='data:image/png;base64,%s'><b>Chopper</b>"
        "<p>Your AI works in its own tabs. You approve what counts.</p>")


def package() -> Path:
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    manifest.pop("key")
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / f"chopper-extension-{manifest['version']}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
        for f in sorted(EXTENSION.iterdir()):
            if f.name != "manifest.json":
                z.write(f, f.name)
    return target


class Shop(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def log_message(self, *a):
        pass


async def pictures() -> None:
    import base64

    from playwright.async_api import async_playwright

    from chopper.mcp.server import build_server
    from chopper.surfaces.browser import bridge, surface
    if bridge.registered():
        raise SystemExit("Chopper's extension is set up on this computer: turn it off in the app first, this would replace the setup")
    shop = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    threading.Thread(target=shop.serve_forever, daemon=True).start()
    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    s = build_server()

    async def call(tool, **args):
        return json.loads((await s.call_tool(tool, args)).content[0].text)

    async def ref(word, action):
        found = await call("find_elements", target={"surface": "browser", "window": "tea-order"}, keywords=[word])
        return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if action in m["actions"])
    try:
        bridge.enable()
        async with async_playwright() as pw:
            head = await pw.chromium.launch()
            tile = await head.new_page(viewport={"width": 440, "height": 280})
            await tile.set_content(TILE % base64.b64encode((EXTENSION / "icon128.png").read_bytes()).decode())
            await tile.screenshot(path=OUT / "tile-440x280.png")
            chrome = await pw.chromium.launch_persistent_context(str(SCRATCH / "chrome"), channel="chrome", headless=False, viewport=None, args=[
                "--enable-unsafe-extension-debugging", "--window-size=1300,900"], ignore_default_args=["--disable-extensions"])
            cdp = await chrome.browser.new_browser_cdp_session()
            await cdp.send("Extensions.loadUnpacked", {"path": str(EXTENSION)})
            for _ in range(60):
                if bridge.status():
                    break
                await asyncio.sleep(0.5)
            page = await head.new_page(viewport={"width": 1280, "height": 800})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await call("browser_navigate", url=f"http://127.0.0.1:{shop.server_port}/", window="tea-order")
            for word, value in (("Tea", "Earl Grey"), ("Tins", "12"), ("Deliver to", "12 Example Street")):
                await call("browser_type", ref=await ref(word, "type"), text=value, window="tea-order")
            await call("browser_click", ref=await ref("Place order", "click"), window="tea-order")  # held for the user
            await page.wait_for_selector(".card .task", timeout=15000)
            await asyncio.sleep(6)
            await page.evaluate("document.getElementById('agentstate').textContent='';document.querySelectorAll('.toast').forEach(t=>t.remove())")
            await page.screenshot(path=OUT / "1-approve-1280x800.png")
            tab = next(p for p in chrome.pages if str(shop.server_port) in p.url)
            await tab.set_viewport_size({"width": 1280, "height": 800})
            await tab.screenshot(path=OUT / "2-tab-1280x800.png")
            await call("browser_close", window="tea-order")
            await chrome.close()
            await head.close()
    finally:
        bridge.disable()
        surface.shutdown()
        subprocess.run(["taskkill", "/PID", str(app.pid), "/T", "/F"], capture_output=True)


if __name__ == "__main__":
    print(package())
    if "--zip-only" not in sys.argv:
        os.environ.update(CHOPPER_DATA_DIR=str(SCRATCH / "data"), CHOPPER_DB=str(SCRATCH / "c.db"), CHOPPER_LOGS_DIR=str(SCRATCH / "logs"),
                          CHOPPER_ARTIFACTS_DIR=str(SCRATCH / "files"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT),
                          CHOPPER_VIEWER_LOCK="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_BROWSER_EXTENSION="true",
                          CHOPPER_BROWSER_MODE="chrome", CHOPPER_SCREENS_HANDOVER="false")
        asyncio.run(pictures())
        print(*sorted(p.name for p in OUT.iterdir()), sep="\n")
    shutil.rmtree(SCRATCH, ignore_errors=True)
    sys.stdout.flush()
    os._exit(0)
