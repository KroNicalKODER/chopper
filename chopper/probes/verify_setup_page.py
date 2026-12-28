"""The setup page (site/): paths, ticks, copied texts, both states of the public links, and no drift from the app's own lists.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_setup_page.py   (cwd = chopper/; headless, no Chopper started)
"""
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

from chopper.agent import catalog, connect

SITE = Path(__file__).resolve().parents[2] / "site"
OUT = Path(tempfile.mkdtemp(prefix="setup-page-"))
results = []


def check(name, ok):
    results.append(bool(ok))
    print("PASS" if ok else "FAIL", name)


with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 860}, permissions=["clipboard-read", "clipboard-write"])
    asked, errors = [], []
    ctx.on("request", lambda r: asked.append(r.url))
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.route("**/links.js", lambda r: r.fulfill(content_type="text/javascript", body="const LINKS={repo:'',installer:'',store:''};"))
    page.goto((SITE / "index.html").as_uri())
    page.evaluate("document.fonts.ready")
    check("not published: says so, offers no dead button", page.locator("text=The installer is not published yet.").is_visible()
          and not page.locator("a:visible:not([href])").count() and page.locator("text=Load unpacked").is_visible())
    page.screenshot(path=OUT / "1.png", full_page=True)
    page.screenshot(path=OUT / "0.png")

    page.check("#exe1")
    page.click("text=From the source code")
    one = page.locator(".strip .n").first
    check("a strip counts the chosen way only", one.inner_text() == "0/3")
    page.click(".seg >> text=Installer")
    page.reload()
    check("ticks survive a reload", one.inner_text() == "1/3" and page.is_checked("#exe1"))
    page.click("#reset")
    check("Clear my ticks", one.inner_text() == "0/3" and page.locator("#reset").is_hidden())

    same = True
    for ai in catalog.available():
        page.select_option("#chatai", ai["name"])
        same &= page.inner_text("#chatcmd") == ai["install"]
    page.click("text=From the source code")
    page.click("text=Use my own agent (MCP)")
    for a in connect.options():
        page.select_option("#mcpai", a["name"])
        place = page.inner_text("#mcpfile")
        same &= a["id"] == "other" or a["where"].startswith(place)
    check("commands and files match the app's own lists", same and page.locator("#mcpai option").count() == len(connect.options()))
    page.locator("#mcp3 ~ div .btn").click()
    check("Copy", "Use Chopper to open example.com" in page.evaluate("navigator.clipboard.readText()"))
    page.screenshot(path=OUT / "2.png", full_page=True)
    wide = []
    for w in (360, 700, 900, 1000):
        page.set_viewport_size({"width": w, "height": 800})
        wide.append(page.evaluate("document.documentElement.scrollWidth<=innerWidth"))
        if w in (360, 1000):
            page.screenshot(path=OUT / f"w{w}.png", full_page=w == 360)
    check("nothing cut off from 360 px up", all(wide))

    page.unroute("**/links.js")
    page.route("**/links.js", lambda r: r.fulfill(content_type="text/javascript",
               body="const LINKS={repo:'https://example.com/r',installer:'https://example.com/i',store:'https://example.com/s'};"))
    page.reload()
    page.click("text=From the source code")
    clone = page.inner_text("#clone")
    page.click(".seg >> text=Installer")
    check("published: buttons lead to the links", page.get_attribute("text=Download for Windows", "href") == "https://example.com/i"
          and page.get_attribute("text=Open the Chrome Web Store", "href") == "https://example.com/s" and "https://example.com/r" in clone
          and page.get_attribute("text=Privacy", "href") == "https://example.com/r/blob/main/PRIVACY.md" and not page.locator(".soon:visible").count())
    check("no error, and nothing loaded from elsewhere", not errors and all(u.startswith("file:") for u in asked))
    print(errors, OUT)
    b.close()
print(f"{sum(results)}/{len(results)}")
sys.exit(not all(results))
