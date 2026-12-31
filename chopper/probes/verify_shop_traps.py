"""Traps found on 20 everyday websites (2026-12-31), as small local pages: a load cut off by the page before, a page that opens empty, a refusal,
a read-only search box, a field emptied while the page still starts, a product's name inside its link.

Headless, guard on, nobody approves. Run: .\\.venv\\Scripts\\python.exe probes\\verify_shop_traps.py   (cwd = chopper/)
"""
import http.server
import os
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_shop_traps")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_BROWSER_EXTENSION="false")
from chopper.core.discovery.contract import BrowserTarget  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS, SEEN = [], []
PAGES = {
    "/late": "<title></title><script>setTimeout(() => document.body.innerHTML = '<h1>Shop</h1>', 1500)</script>",
    "/empty": "<title></title><script>window.waf = 1</script>",
    "/denied": "<title>Access Denied</title><h1>Access Denied</h1>",
    "/doors": "<title>doors</title><a href='/denied'>Tents</a> <a href='/empty'>Boats</a> <a href='/late'>Shoes</a> <a href='#x'>Top</a>",
    "/cut": "<title>cut</title><h1>Tents</h1>",
    "/readonly": "<title>r</title><input readonly placeholder='Search for phones' onclick=\"this.outerHTML = '<input placeholder=\\'Search for phones\\'>'\">",
    "/starting": "<title>s</title><input placeholder='Search shoes' oninput=\"if (!window.up) { this.value = ''; setTimeout(() => window.up = 1, 200) }\">",
    "/list": """<title>l</title><a href="/shoe"><img alt="Acme Men Derby Shoes" src="data:,"><div><h4>Derby Shoes</h4><p>Rs. 99</p></div></a>
        <a href="/buy1"><h4>Buy now</h4><p>Rs. 99, a very long name of a product with many more words than a button has</p></a>
        <a href="/buy3"> PAY NOW <img alt="right-arrow" src="data:,"></a>
        <a href="/shoe?next"> NEXT <img alt="right-arrow" src="data:,"></a>
        <a href="/buy4"><h4>Blue one</h4> Buy it now <img alt="right-arrow" src="data:,"></a>
        <h3><a href="/shoe?rotor"><div><span>rotor/<em>Heli</em>-Game</span></div></a></h3>
        <a href="/buy2" aria-label="Buy now"><h4>Grey one</h4></a>""",
    "/ads": """<title>a</title><form role=search><input type=search placeholder="Rain Coats"></form>
        <script>let n = 0; setInterval(() => document.querySelector('input').placeholder = 'Tent ' + ++n, 100)</script>""",
    "/shoe": "<title>shoe</title><h1>Derby</h1>", "/buy1": "<title>b</title>x", "/buy2": "<title>b</title>x"}


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name} {info}", flush=True)


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        SEEN.append(self.path)
        gone = self.path == "/cut" and SEEN.count("/cut") == 1  # an answer without a page ends a load the same way
        self.send_response(204 if gone else 200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if not gone:
            self.wfile.write(b"<!doctype html>" + PAGES.get(self.path, "").encode())

    def log_message(self, *a):
        pass


web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=web.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{web.server_port}"


def find(name):
    return surface.BrowserDiscovery().find_elements(BrowserTarget(surface="browser"), [name], 1)["data"]["results"]


def ref(name, role=""):
    return next((m["ref"] for r in find(name) for m in r["matches"] if role in m["path"].split(" > ")[-1]), "none")


try:
    surface.navigate(f"{base}/shoe")
    cut = surface.navigate(f"{base}/cut")
    check("1 a load that was cut off is tried once more", cut["ok"] and cut["data"]["title"] == "cut", cut["error"] and cut["error"]["message"][:80])
    late = surface.navigate(f"{base}/late")
    check("2 a page that fills itself a little later is waited for", late["ok"] and ref("Shop") != "none" and "empty" not in late["data"])
    empty = surface.navigate(f"{base}/empty")
    check("3 a page that stays empty is said to be empty", empty["ok"] and "empty" in empty["data"])
    denied = surface.navigate(f"{base}/denied")
    check("4 a refusal is named", denied["data"].get("user_needed") == "access denied", denied["data"])
    said = {}
    for name in ("Tents", "Boats", "Shoes", "Top"):
        surface.navigate(f"{base}/doors")
        said[name] = surface.click(ref(name))["data"]
    check("4a a click that ends on a refusal, an empty or a late page says the same as opening it",
          said["Tents"].get("user_needed") == "access denied" and "empty" in said["Boats"]
          and not {"empty", "user_needed"} & {*said["Shoes"], *said["Top"]} and said["Shoes"]["changed"], said)
    surface.navigate(f"{base}/readonly")
    t = time.monotonic()
    ro = surface.type_text(ref("Search for phones"), "tent", False)
    took = time.monotonic() - t
    check("5 a read-only box is named at once", not ro["ok"] and "read-only" in ro["error"]["message"] and took < 3, f"{took:.1f} s")
    surface.click(ref("Search for phones"))
    real = surface.type_text(ref("Search for phones"), "tent", False)
    check("6 and after a click the real one takes the text", real["ok"], real["error"])
    surface.navigate(f"{base}/starting")
    st = surface.type_text(ref("Search shoes"), "derby", False)
    check("7 a field the starting page emptied is typed again", st["ok"], st["error"])
    surface.navigate(f"{base}/list")
    for n, (name, what) in enumerate({"Buy now": "its own words", "Grey one": "the link's name"}.items(), 8):
        out = surface.click(ref(name, "heading"))
        check(f"{n} words in a link that buys ask the user ({what})", (out["error"] or {}).get("code") == "APPROVAL" and "/buy1" not in SEEN and "/buy2" not in SEEN, out["error"] and out["error"]["message"][:90])
    out = surface.click(ref("Derby Shoes", "heading"))
    check("10 a product's name in its link can be clicked", out["ok"] and out["data"]["title"] == "shoe", out["error"])
    surface.navigate(f"{base}/list")
    pay = find("PAY NOW")[0]["matches"]
    nameless = pay[0].get("press") or next(m["ref"] for m in find("link")[0]["matches"] if m.get("nth", "").startswith("3 of"))
    out = surface.click(nameless)
    check("11 a link listed without its name is judged by its words", (out["error"] or {}).get("code") == "APPROVAL" and "/buy3" not in SEEN, out["error"] and out["error"]["message"][:90])
    hit = find("NEXT")[0]["matches"][0]
    out = surface.click(hit.get("press") or hit["ref"])
    check("12 loose words on a link name what to press", out["ok"] and "next" in out["data"]["url"], hit)
    surface.navigate(f"{base}/list")
    hit = find("Blue one")[0]["matches"]
    out = surface.click(next(m["ref"] for m in hit if "heading" in m["path"].split(" > ")[-1]))
    check("17 a harmless word is judged with the rest of its nameless link", (out["error"] or {}).get("code") == "APPROVAL" and "/buy4" not in SEEN, (out["error"], [m["path"] for m in hit]))
    hit = find("rotor/Heli-Game")[0]["matches"][0]
    out = surface.click(hit.get("press") or hit["ref"])
    check("14 a heading names the link in it", out["ok"] and "rotor" in out["data"]["url"], hit)

    def crash(w):
        try:
            w.page.goto("chrome://crash", timeout=3000)
        except Exception:
            pass
        return surface.ok({})
    surface._run("main", crash)
    told = surface.press_key("Escape")
    check("16 the agent is told that the tab crashed", "crashed" in ((told["error"] or {}).get("message") or ""), told["error"])
    surface._run("main", crash, create=True) if surface.navigate(f"{base}/shoe")["ok"] else None
    out = surface.navigate(f"{base}/shoe")
    check("15 after a tab crashed the next address opens", out["ok"] and out["data"]["title"] == "shoe", out["error"])
    surface.navigate(f"{base}/ads")
    box = find("searchbox")[0]["matches"][0]["ref"]
    time.sleep(0.5)
    out = surface.type_text(box, "tent", True)
    check("13 a search box that keeps changing its label takes the text", out["ok"], out["error"])
finally:
    surface.shutdown()
print(f"\n{sum(CHECKS)}/{len(CHECKS)}; {RUN}", flush=True)
os._exit(0 if all(CHECKS) and len(CHECKS) == 18 else 1)
