"""B20: the built installer, installed into a test folder with its own data, without the project's Python on the path.

Install -> first start (a damaged download, Try again, the real model) -> second start only opens the page -> record and
replay through the installed MCP server -> Quit -> update while running -> uninstall keeps the data -> /DELETEDATA=1
deletes it. The model comes from a local server (artifacts/installer/dl/model.whl) so the probe is quick and repeatable.
It creates and removes the user's real Start menu entry and uninstall entry. Build first: installer/build.py
Run: .\\.venv\\Scripts\\python.exe probes\\verify_installer.py   (cwd = chopper/)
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

import psutil
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from playwright.async_api import async_playwright

ART = Path(__file__).resolve().parents[2] / "artifacts"
RUN = ART / time.strftime("%Y%m%d_%H%M%S_verify_installer")
RUN.mkdir(parents=True)
SETUP = max((ART / "installer").glob("ChopperSetup-*.exe"), key=lambda p: p.stat().st_mtime)
MODEL = ART / "installer" / "dl" / "model.whl"
APP, HOME = RUN / "app", RUN / "home"
PY = APP / "chopper-runtime" / "python.exe"
LINK = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Chopper.lnk"
REAL_DATA = Path(os.environ["LOCALAPPDATA"]) / "Chopper"
PORT, FILES_PORT = 8810, 8811
OPENED = RUN / "opened.py"  # stands in for the browser: notes each page Chopper opens
OPENED.write_text("import sys, pathlib\nwith pathlib.Path(__file__).with_suffix('.txt').open('a') as f: f.write(sys.argv[1] + '\\n')\n")
CHECKS: list[tuple[str, bool]] = []
STATE = {"damaged": True}


class Files(BaseHTTPRequestHandler):
    def do_GET(self):
        size = 5 * 2**20 if STATE["damaged"] else MODEL.stat().st_size
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with MODEL.open("rb") as f:
            while size > 0 and (chunk := f.read(min(2**20, size))):
                self.wfile.write(chunk)
                size -= len(chunk)
                time.sleep(0.02)

    def log_message(self, *a):
        pass


def clean_env():
    """A user's environment: no Python, no conda, no Chopper settings except the test's own folders."""
    keep = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "USERNAME", "APPDATA",
            "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "HOMEDRIVE", "HOMEPATH")
    tmp = RUN / "tmp"
    tmp.mkdir(exist_ok=True)
    return {**{k: v for k, v in os.environ.items() if k.upper() in keep}, "PATH": r"C:\Windows\System32;C:\Windows",
            "TEMP": str(tmp), "TMP": str(tmp), "CHOPPER_HOME": str(HOME), "CHOPPER_VIEWER_PORT": str(PORT),
            "CHOPPER_AGENT_ADAPTER": "stub", "CHOPPER_VIEWER_LOCK": "false", "CHOPPER_TASKS_OPEN_VIEWER": "false", "CHOPPER_BROWSER_HEADLESS": "true",
            "CHOPPER_BROWSER_PERSISTENT": "false",
            "CHOPPER_FIRST_RUN_MODEL_URL": f"http://127.0.0.1:{FILES_PORT}/model.whl",
            "BROWSER": f'"{Path(sys.executable).as_posix()}" "{OPENED.as_posix()}" %s'}  # not the user's browser


ENV = clean_env()


def check(name, cond, info=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f" ({info})" if info else ""), flush=True)


def api(path, method="GET"):
    try:
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        c.request(method, path, "{}" if method == "POST" else None, {"X-Chopper": "1", "Content-Type": "application/json"})
        return json.loads(c.getresponse().read())
    except (OSError, ValueError):
        return None


async def until(cond, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if v := cond():
            return v
        await asyncio.sleep(0.3)
    return cond()


def ours():
    return [p for p in psutil.process_iter(["exe"]) if (p.info["exe"] or "").lower().startswith(str(APP).lower())]


def data(cmd):
    """The real data folder through cmd.exe: the Store's Python is shown a private copy of what it writes there."""
    assert " " not in str(REAL_DATA)
    return subprocess.run("cmd /c " + cmd.replace("$", str(REAL_DATA)), capture_output=True, text=True).returncode == 0


def install(log):
    t = time.monotonic()
    code = subprocess.run([SETUP, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={APP}", f"/LOG={RUN / log}"],
                          env=ENV, timeout=300).returncode
    return code, round(time.monotonic() - t)


async def uninstall(*args):
    subprocess.run([APP / "unins000.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", *args], env=ENV, timeout=300)
    await until(lambda: not (APP / "unins000.exe").exists(), 180)  # it finishes in a copy of itself


def start_like_the_menu():
    target = subprocess.run(["powershell", "-NoProfile", "-Command",
                             f"$l=(New-Object -ComObject WScript.Shell).CreateShortcut('{LINK}');$l.TargetPath;$l.Arguments"],
                            capture_output=True, text=True).stdout.split("\n")
    subprocess.Popen([target[0].strip(), *target[1].split()], env=ENV, cwd=RUN)
    return target[0].strip()


async def call(s, name, **args):
    text = (await s.call_tool(name, args)).content[0].text
    assert text.startswith("{"), f"{name}: {text[:600]}"
    out = json.loads(text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:700], flush=True)
    return out


async def installed_replay():
    """The installed MCP server, driven over stdio as an agent host does; leaves one screen handed to the user."""
    params = StdioServerParameters(command=str(PY), args=["-m", "chopper.mcp.server"], env=ENV, cwd=str(RUN))
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        await call(s, "record_start", slug="form", title="Form")
        sid = (await call(s, "start_session"))["data"]["session_id"]
        win = (await call(s, "launch_app", session_id=sid, argv=[str(PY), "-m", "chopper.testapp"]))["data"]["window"]
        target = {"surface": "desktop", "session_id": sid, "hwnd": win["hwnd"]}
        found = await call(s, "find_elements", target=target, keywords=["Customer name"])
        ref = next(m["ref"] for r in found["data"]["results"] for m in r["matches"]
                   if "value" in m["actions"])
        await call(s, "set_value", session_id=sid, hwnd=win["hwnd"], query={"ref": ref}, value="Acme")
        await call(s, "end_session", session_id=sid)
        await call(s, "record_stop")
        return await call(s, "replay", slug="form")


async def main():
    assert not REAL_DATA.exists() and not LINK.exists(), "a real Chopper is installed: this probe would touch it"
    server = ThreadingHTTPServer(("127.0.0.1", FILES_PORT), Files)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    code, took = install("install.log")
    check("1 installs without admin into the chosen folder, with a Start menu entry", code == 0 and PY.exists()
          and LINK.exists(), f"exit {code}, {took} s")
    try:
        target = start_like_the_menu()
        check("2 the Start menu entry starts the installed copy, without a console", target.lower() == str(
            PY.with_name("pythonw.exe")).lower() and await until(lambda: api("/api/first-run")), target)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.wait_for_selector("#coverretry:not([hidden])", timeout=30000)
            text = await page.inner_text("#covertext")
            await page.screenshot(path=str(RUN / "first_start_failed.png"))
            check("3 a damaged download is refused and nothing of it stays", "damaged" in text
                  and not list((APP / "chopper-models").iterdir()), text)
            STATE["damaged"] = False
            await page.click("#coverretry")
            await page.wait_for_function("/\\d+ of 382 MB/.test(document.querySelector('#covertext').textContent)")
            await page.screenshot(path=str(RUN / "first_start.png"))
            await page.wait_for_selector("#cover[hidden]", state="attached", timeout=120000)
            check("4 Try again downloads the model with progress, then the app opens", not api("/api/first-run")["needed"])
            start_like_the_menu()
            opened = await until(lambda: (RUN / "opened.txt").exists()
                                 and len((RUN / "opened.txt").read_text().split()) == 2)
            apps = [p for p in ours() if p.info["exe"].endswith("pythonw.exe") and "chopper" in p.cmdline()]
            check("5 a second start only opens the page again", opened and len(apps) == 1, f"{len(apps)} app process")
            out = await installed_replay()
            check("6 a Chop recorded with the installed copy replays", out["ok"] and out["data"]["state"] == "completed" and out["data"]["model_calls"] == 0,
                  out["data"] and out["data"].get("state"))
            check("7 data is in the user's folder, none in the program folder", (HOME / "data" / "chopper.db").exists()
                  and not (APP / "data").exists() and not (APP / "logs").exists())
            await page.click("#nav-quit")
            await page.click("dialog.ask button:has-text('Quit')")
            gone = await until(lambda: api("/api/first-run") is None)
            title = await page.inner_text("#covertitle")
            check("8 Quit in the page ends the app and says so", gone and title == "Chopper has quit")
            await b.close()
        start_like_the_menu()
        await until(lambda: api("/api/first-run"))
        code, took = install("update.log")
        check("9 an update over a running Chopper ends it and keeps the model and the data", code == 0 and not ours()
              and list((APP / "chopper-models").glob("en_core_web_lg")) and (HOME / "data" / "chopper.db").exists(),
              f"exit {code}, {took} s, {len(ours())} left running")
        start_like_the_menu()
        await until(lambda: api("/api/first-run"))
        check("10 the updated copy starts without downloading again", api("/api/first-run")["needed"] is False)
        assert data("mkdir $ && echo probe> $\\probe.txt")
        await uninstall()
        left = [p.name for p in APP.iterdir()] if APP.exists() else []
        check("11 uninstall ends the app, removes the program and the menu entry, keeps the user's data",
              not left and not ours() and not LINK.exists() and data("dir $\\probe.txt")
              and (HOME / "data" / "chopper.db").exists(), left)
        install("again.log")
        kept = data("dir $\\probe.txt")
        await uninstall("/DELETEDATA=1")
        check("12 only when told to does it delete the data folder", kept and await until(lambda: not data("dir $"), 10))
    finally:
        if (APP / "unins000.exe").exists():
            await uninstall()
        data("del $\\probe.txt & rmdir $")  # rmdir removes only an empty folder
    print(f"\n{sum(ok for _, ok in CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return all(ok for _, ok in CHECKS)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
