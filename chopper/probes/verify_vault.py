"""B9: the vault. A password typed in Mission Control's Vault view (masked) is saved DPAPI-encrypted; the agent sees only
its key, types it with {{vault:key}}, the recorded Chop keeps the reference, and a replay in a fresh process types the
real value into a local page's password field. The value must never appear in chopper.db, logs, tool results, the
vault file itself (ciphertext only) or the Vault API. Viewer as a subprocess on scratch DBs, headless Chromium.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_vault.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.client
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_vault")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_VAULT_DB"] = str(RUN / "vault.db")
os.environ["CHOPPER_LOGS_DIR"] = str(RUN / "logs")
os.environ["CHOPPER_VIEWER_PORT"] = PORT = os.environ.get("CHOPPER_VIEWER_PORT", "8797")
os.environ["CHOPPER_AGENT_ADAPTER"] = "stub"
os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium")
os.environ["CHOPPER_GUARD_ENABLED"] = "false"
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")
os.environ["CHOPPER_REPAIR_HOLD_S"] = "0"
from playwright.async_api import async_playwright  # noqa: E402

from chopper.mcp.server import build_server  # noqa: E402
from made_up import made_up  # noqa: E402

SECRET = made_up(18, "vault") + "#"
PAGE = ("<!doctype html><title>Vault probe</title><form><label>Username <input name=u></label>"
        "<label>Password <input type=password name=p oninput=\"fetch('/got?v='+encodeURIComponent(this.value))\"></label>"
        "</form>")
GOT: list[str] = []
RESULTS: list[str] = []
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def request(method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", int(PORT), timeout=10)
    conn.request(method, path, body=body, headers={"Host": f"127.0.0.1:{PORT}", **(headers or {})})
    r = conn.getresponse()
    raw = r.read()
    return r.status, raw.decode("utf-8", "replace")


class Page(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/got":
            GOT.append(parse_qs(u.query).get("v", [""])[0])
            self.send_response(204)
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, *a):
        pass


async def call(s, tool, /, **args):
    out = json.loads((await s.call_tool(tool, args)).content[0].text)
    RESULTS.append(json.dumps(out))
    print(f"== {tool} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:240])
    return out


async def find_ref(s, keyword):
    found = await call(s, "find_elements", target={"surface": "browser"}, keywords=[keyword])
    return found["data"]["results"][0]["matches"][0]["ref"]


async def ui(page):
    await page.goto(f"http://127.0.0.1:{PORT}/")
    await page.click("#nav-vault")
    check("the value field is masked (type=password)", await page.get_attribute("#vvalue", "type") == "password")
    await page.fill("#vlabel", "Site password")
    key = await page.input_value("#vkey")
    await page.select_option("#vcat", "credential")
    await page.fill("#vvalue", SECRET)
    await page.click("#vaultform button[type=submit]")
    await page.wait_for_selector("#vaultmsg:has-text('Saved.')")
    await page.wait_for_selector("text={{vault:site.password}}")
    await page.screenshot(path=str(RUN / "vault_view.png"))
    html = await page.content()
    check(f"saved from the page under the key typed from its label ({key})", key == "site.password")
    check("the page never holds the value after saving", SECRET not in html and await page.input_value("#vvalue") == "")
    status, body = request("GET", "/api/vault")
    check("the Vault API lists the key, never the value", status == 200 and "site.password" in body and SECRET not in body)
    status, _ = request("POST", "/api/vault/set", json.dumps({"key": "x.y", "value": "z"}), {"Content-Type": "application/json"})
    check("a write without the X-Chopper header is refused", status == 403)


async def agent(s, url):
    keys = (await call(s, "list_vault_keys"))["data"]["items"]
    check("list_vault_keys shows key, label and kind only",
          keys == [{"key": "site.password", "label": "Site password", "category": "credential"}])
    await call(s, "record_start", slug="vault-login", title="probe: type a vault password")
    await call(s, "browser_navigate", url=url)
    typed = await call(s, "browser_type", ref=await find_ref(s, "Password"), text="{{vault:site.password}}")
    await call(s, "browser_close")
    rec = await call(s, "record_stop")
    await asyncio.sleep(0.5)
    check("browser_type with {{vault:site.password}} typed the real value (read back) and the page got it",
          typed["ok"] and SECRET in GOT and rec["ok"])
    await call(s, "browser_navigate", url=url)
    bad = await call(s, "browser_type", ref=await find_ref(s, "Password"), text="{{vault:nope.missing}}")
    check("an unknown vault key is refused", not bad["ok"] and "nope.missing" in json.dumps(bad["error"]))
    await call(s, "browser_close")
    pol = await call(s, "check_command_policy", argv=["python", "-c", "print(open('data/vault.db','rb').read())"])
    check("the terminal policy flags reading vault.db as high risk", pol["ok"] and pol["data"]["policy"]["risk"] == "high")


def replay_in_fresh_process():
    code = ("import asyncio,json;from chopper.mcp.server import build_server\n"
            "async def m():\n s=build_server();o=json.loads((await s.call_tool('replay',{'slug':'vault-login'})).content[0].text)\n"
            " print('RESULT '+json.dumps(o))\nasyncio.run(m())")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, env=os.environ.copy())
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), "RESULT {}")
    RESULTS.append(line)
    return json.loads(line[7:])


def leaks() -> list[str]:
    found = []
    raw = SECRET.encode()
    for f in [p for p in RUN.rglob("*") if p.is_file() and p.suffix not in (".png",)]:
        data = f.read_bytes()
        if raw in data or SECRET.encode("utf-16-le") in data:
            found.append(str(f.relative_to(RUN)))
    found += ["tool results"] if any(SECRET in r for r in RESULTS) else []
    return found


async def main():
    web = RUN / "web"
    web.mkdir()
    (web / "index.html").write_text(PAGE, encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Page, directory=str(web)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}/index.html"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        for _ in range(60):
            try:
                request("GET", "/api/vault")
                break
            except OSError:
                await asyncio.sleep(0.25)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1500, "height": 1000})
            await ui(page)
            await agent(s, url)
            n = len(GOT)
            out = replay_in_fresh_process()
            await asyncio.sleep(0.5)
            check("a replay in a fresh process typed the value again (0 model calls)",
                  out.get("ok") and out["data"]["state"] == "completed" and GOT[n:].count(SECRET) >= 1)
            await page.click("#nav-vault")
            await page.click(".vitem button:has-text('Delete')")
            await page.click("dialog.ask button:has-text('Delete')")
            await page.wait_for_function("!document.querySelector('.vitem')")
            gone = replay_in_fresh_process()
            check("after the user deletes the key, the replay stops at that step with POLICY",
                  not gone.get("ok") and "site.password" in json.dumps(gone.get("error")))
            await b.close()
    finally:
        await call(s, "browser_close")
        viewer.terminate()
        viewer.wait(10)
        httpd.shutdown()
    left = leaks()
    check(f"the value appears nowhere: DBs, logs, results, vault file ({left or 'clean'})", not left)
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
