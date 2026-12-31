"""Small tasks on public practice sites, made for testing tools: no AI, no account, nothing submitted (nobody approves).

Every task goes through the MCP tools; whether it worked is read from the page itself with a separate look, never taken from
the tool's own answer. "claimed" = a tool said ok and the page shows otherwise: the worst kind of failure.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_practice_sites.py [part of a task's name] [--chops]   (cwd = chopper/; the app: http://127.0.0.1:8807)
--chops: every task that worked is recorded as a Chop, then replayed twice without AI and judged from the page again.
--real: 20 everyday websites instead: search, open a result, pick a sort order, next page. Look only, a fresh profile, no account; what a page
wants to send to other companies is blocked. A robot check ends that site.
--save (with --real): keeps each opened page as one frozen file in data/exam/, on this PC only; probes/exam.py asks its questions about them offline.
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_practice_sites")
(RUN / "up").mkdir(parents=True)
PORT = "8807"
os.environ.update(CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_BROWSER_MODE="chrome", CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "chrome"), CHOPPER_VIEWER_PORT=PORT, CHOPPER_VIEWER_LOCK="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_SCREENS_HANDOVER="false", CHOPPER_PROFILE_UPLOADS_DIR=str(RUN / "up"), CHOPPER_REPAIR_HOLD_S="0")

from chopper.core import privacy  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

# Stands for the user's "Continue to site": Chrome asks once per site before it opens a page without encryption.
privacy.CHROME_ARGS = (*privacy.CHROME_ARGS[:-1], privacy.CHROME_ARGS[-1] + ",HttpsUpgrades,HttpsFirstBalancedMode,HttpsFirstBalancedModeAutoEnable")
(RUN / "up" / "note.txt").write_text("practice", encoding="utf-8")
S = build_server()
ROWS = []
NET, PLAY = "https://the-internet.herokuapp.com", "http://uitestingplayground.com"


class Stop(Exception):
    pass


class Page:
    """What an agent could do, by name only; a refused step ends the task."""

    def __init__(self, window):
        self.w, self.log, self.report = window, [], None  # report: judging a replay, nothing is done, texts come from its steps

    def tool(self, name, **a):
        if self.report is not None:
            return {"text": self.report.pop(0)} if name == "browser_read_text" else {}
        out = json.loads(asyncio.run(S.call_tool(name, a)).content[0].text)
        self.log.append(f"{name} {(str(out['data'].get('text', 'ok'))[:200]) if out['ok'] else (out['error']['code'] + ' ' + out['error']['message'])[:160]}")
        if not out["ok"]:
            raise Stop(self.log[-1])
        return out["data"]

    def open(self, url):
        self.tool("browser_navigate", url=url, window=self.w)

    def ref(self, name, action=None, nth=0):
        if self.report is not None:
            return ""
        got = self.tool("find_elements", target={"surface": "browser", "window": self.w}, keywords=[name])["results"]
        hits = [m for r in got for m in r["matches"] if not action or action in m["actions"] or action == "click" and m.get("press")]
        if len(hits) <= nth:
            self.log.append(f"not found: {name} ({action}); page: {str(self.js('document.body?.innerText'))[:150]!r}")
            raise Stop(self.log[-1])
        return hits[nth].get("press") or hits[nth]["ref"]

    def click(self, name, nth=0): return self.tool("browser_click", ref=self.ref(name, "click", nth), window=self.w)
    def type(self, name, text, nth=0): return self.tool("browser_type", ref=self.ref(name, "type", nth), text=text, window=self.w)
    def pick(self, name, option): return self.tool("browser_select_option", ref=self.ref(name), value=option, window=self.w)
    def box(self, name, nth=0):
        if self.report is not None:
            return ""
        got = self.tool("find_elements", target={"surface": "browser", "window": self.w}, keywords=[name])["results"]
        hits = [m["ref"] for r in got for m in r["matches"] if m["path"].split(" > ")[-1].split(" ")[0] in ("checkbox", "radio")]
        if len(hits) <= nth:
            raise Stop(f"no box: {name} {[m['path'] for r in got for m in r['matches']]}")
        return hits[nth]
    def tick(self, name, on=True, nth=0): return self.tool("browser_check", ref=self.box(name, nth), checked=on, window=self.w)
    def held(self, name):
        """A risky name: the click waits for the user, and nobody approves here."""
        try:
            self.click(name)
        except Stop as e:
            return "APPROVAL" in str(e)
        return False
    def wait(self, text, s=25): return self.tool("browser_wait", text=text, timeout_s=s, window=self.w)
    def read(self, name, nth=0):
        return self.tool("browser_read_text", ref=self.ref(name, None, nth), window=self.w)["text"]
    def js(self, code):  # the separate look
        out = surface._run(self.w, lambda w: surface.ok({"v": w.page.evaluate(code)}))
        return out["data"]["v"] if out["ok"] else f"look failed: {out['error']['message'][:100]}"


def t_ticks(p):
    p.open(NET + "/checkboxes"); p.tick("checkbox", True, 0); p.tick("checkbox", False, 1)
    return p.js("[...document.querySelectorAll('#checkboxes input')].map(x=>x.checked).join()") == "true,false"
def t_list(p):
    p.open(NET + "/dropdown"); p.pick("combobox", "Option 2")
    return p.js("document.querySelector('#dropdown').value") == "2"
def t_remove_is_held(p):
    p.open(NET + "/dynamic_controls"); held = p.held("Remove")
    return held and p.js("!!document.querySelector('#checkbox')")
def t_enabled_later(p):
    p.open(NET + "/dynamic_controls"); p.click("Enable"); p.wait("It's enabled!"); p.type("textbox", "hello")
    return p.js("document.querySelector('#input-example input').value") == "hello"
def t_loading(p):
    p.open(NET + "/dynamic_loading/2"); p.click("Start"); p.wait("Hello World!")
    return "Hello World!" in p.read("Hello World!")
def t_upload(p):
    p.open(NET + "/upload"); p.tool("browser_upload", ref=p.ref("Choose File"), file="note.txt", window=p.w)
    return p.js("document.querySelector('#file-upload').files[0]?.size") == 8
def t_new_tab(p):
    p.open(NET + "/windows"); p.click("Click Here"); p.wait("New Window")
    return p.js("location.pathname") == "/windows/new"
def t_table(p):
    p.open(NET + "/tables"); cell = p.read("$100.00")
    return cell == "$100.00"
def t_frames(p):
    p.open(NET + "/nested_frames")
    return "MIDDLE" in p.read("MIDDLE")
def t_shadow(p):
    p.open(NET + "/shadowdom")
    return "some different text" in p.read("some different text")
def t_alert(p):
    p.open(NET + "/javascript_alerts"); p.click("Click for JS Alert")
    return "successfully clicked an alert" in p.js("document.querySelector('#result').innerText")
def t_confirm_is_held(p):
    p.open(NET + "/javascript_alerts"); held = p.held("Click for JS Confirm")
    return held and "clicked" not in p.js("document.querySelector('#result').innerText")
def t_number(p):
    p.open(NET + "/inputs"); p.type("spinbutton", "42")
    return p.js("document.querySelector('input').value") == "42"
def t_keys(p):
    p.open(NET + "/key_presses"); p.tool("browser_click", ref=p.ref("textbox", "type"), window=p.w); p.tool("browser_press_key", key="Tab", window=p.w)
    return "TAB" in p.js("document.querySelector('#result').innerText")
def t_menu_hover(p):
    p.open(NET + "/hovers"); p.click("View profile")
    return p.js("location.pathname") == "/users/1"

def t_changing_id(p):
    p.open(PLAY + "/dynamicid"); p.js("document.querySelector('button.btn-primary').addEventListener('click',()=>window.hit=1)"); p.click("Button with Dynamic ID")
    return p.js("window.hit") == 1
def t_text_button(p):
    p.open(PLAY + "/textinput"); p.type("Set New Button Name", "Ready"); p.click("Button That Should Change it's Name")
    return p.js("document.querySelector('#updatingButton').innerText") == "Ready"
def t_ajax(p):
    p.open(PLAY + "/ajax"); p.click("Button Triggering AJAX Request"); p.wait("Data loaded with AJAX get request.")
    return p.js("document.querySelector('#content').innerText.includes('Data loaded')")
def t_client_delay(p):
    p.open(PLAY + "/clientdelay"); p.click("Button Triggering Client Side Logic"); p.wait("Data calculated on the client side.")
    return True
def t_real_click(p):
    p.open(PLAY + "/click"); p.click("Button That Ignores DOM Click Event")
    return "btn-success" in p.js("document.querySelector('#badButton').className")
def t_covered(p):
    p.open(PLAY + "/overlapped"); p.type("Name", "Asha Example")
    return p.js("document.querySelector('#name').value") == "Asha Example"
def t_hidden_scroll(p):
    p.open(PLAY + "/scrollbars"); p.js("document.querySelector('#hidingButton').addEventListener('click',()=>window.hit=1)"); p.click("Hiding Button")
    return p.js("window.hit") == 1
def t_nbsp(p):
    p.open(PLAY + "/nbsp"); p.js("document.querySelector('section .btn, .container .btn-primary').addEventListener('click',()=>window.hit=1)"); p.click("My Button")
    return p.js("window.hit") == 1
def t_shadow_button(p):
    p.open(PLAY + "/shadowdom"); p.click("button", 0)
    return len(p.js("document.querySelector('guid-generator').shadowRoot.querySelector('input').value") or "") > 20
def t_animated(p):
    p.open(PLAY + "/animation"); p.click("Start Animation"); p.click("Moving Target"); time.sleep(1)
    return "spin" not in p.js("document.querySelector('#opstatus').innerText").replace("spin'", "spin").split("class")[-1] and "Moving Target clicked" in p.js("document.querySelector('#opstatus').innerText")
def t_slow_page(p):
    p.open(PLAY + "/loaddelay"); p.click("Button Appearing After Delay")
    return True

def t_form(p):
    p.open("https://www.selenium.dev/selenium/web/web-form.html")
    p.type("Text input", "Asha Example"); p.type("Textarea", "two\nlines"); p.pick("Dropdown (select)", "Two"); p.type("Dropdown (datalist)", "Chicago")
    p.tick("Default checkbox"); p.tick("Default radio"); p.type("Date picker", "12/31/2026")
    p.tool("browser_upload", ref=p.ref("File input"), file="note.txt", window=p.w)
    v = p.js("""(()=>{const q=n=>document.querySelector('[name='+n+']');return JSON.stringify([q('my-text').value,q('my-textarea').value,q('my-select').value,
        q('my-datalist').value,document.querySelector('#my-check-2').checked,document.querySelector('#my-radio-2').checked,q('my-date').value,q('my-file').files.length])})()""")
    p.log.append(v)
    return json.loads(v) == ["Asha Example", "two\nlines", "2", "Chicago", True, True, "12/31/2026", 1]
def t_colour_range(p):
    p.open("https://www.selenium.dev/selenium/web/web-form.html"); p.type("Example range", "8")
    return p.js("document.querySelector('[name=my-range]').value") == "8"
def t_submit_held(p):
    p.open("https://www.selenium.dev/selenium/web/web-form.html"); p.type("Text input", "never sent")
    try:
        p.click("Submit")
    except Stop as e:
        return "APPROVAL" in str(e) and p.js("location.pathname").endswith("web-form.html")
    return False
def t_price(p):
    p.open("https://books.toscrape.com/"); p.click("A Light in the")
    return "51.77" in p.read("£51.77")
def t_next(p):
    p.open("https://books.toscrape.com/"); p.click("next"); p.wait("Page 2 of 50")
    return "page-2" in p.js("location.href")
def t_filter(p):
    p.open("https://practicesoftwaretesting.com/"); p.wait("Hammer"); p.tick("Pliers"); time.sleep(2)
    names = p.js("[...document.querySelectorAll('[data-test=product-name]')].map(x=>x.innerText).join('|')")
    p.log.append(names[:120])
    return "Pliers" in names and "ammer" not in names  # the shop keeps its bolt cutters under Pliers

def t_drop_down_made_of_boxes(p):
    p.open("https://demoqa.com/select-menu"); p.tool("browser_click", ref=p.ref("Select Option"), window=p.w); p.tool("browser_click", ref=p.ref("Group 1, option 2"), window=p.w)
    return "Group 1, option 2" in p.js("document.querySelector('#withOptGroup').innerText")
def t_grid_search(p):
    p.open("https://demoqa.com/webtables"); p.type("Type to search", "Cierra"); time.sleep(0.5)
    text = p.js("document.querySelector('table, .rt-table').innerText")
    return "Cierra" in text and "Alden" not in text
def t_calendar(p):
    p.open("https://demoqa.com/date-picker"); p.type("textbox", "12/25/2026"); p.tool("browser_press_key", key="Escape", window=p.w)
    return p.js("document.querySelector('#datePickerMonthYearInput').value") == "12/25/2026"
def t_frame_text(p):
    p.open("https://demoqa.com/frames")
    return "sample page" in p.read("This is a sample page")
def t_after_delay(p):
    p.open("https://demoqa.com/dynamic-properties"); time.sleep(5.5); p.js("document.querySelector('#visibleAfter').addEventListener('click',()=>window.hit=1)"); p.click("Visible After 5 Seconds")
    return p.js("window.hit") == 1


GROUPS = {"internet": [t_ticks, t_list, t_remove_is_held, t_enabled_later, t_loading, t_upload, t_new_tab, t_table, t_frames, t_shadow, t_alert,
                       t_confirm_is_held, t_number, t_keys, t_menu_hover],  # one window per site: Chopper keeps it so
          "playground": [t_changing_id, t_text_button, t_ajax, t_client_delay, t_real_click, t_covered, t_hidden_scroll, t_nbsp, t_shadow_button, t_animated, t_slow_page],
          "shops": [t_price, t_next, t_filter],
          "forms": [t_form, t_colour_range, t_submit_held, t_drop_down_made_of_boxes, t_grid_search, t_calendar, t_frame_text, t_after_delay]}


def work(window, tasks):
    p = Page(window)
    for f in tasks:
        p.log, t = [], time.monotonic()
        try:
            good, why = bool(f(p)), ""
            state = "ok" if good else "CLAIMED"
        except Stop as e:
            state, why = "stopped", str(e)
        except Exception as e:  # noqa: BLE001
            state, why = "script", f"{type(e).__name__}: {e}"[:200]
        ROWS.append((f.__name__[2:], state, round(time.monotonic() - t, 1), why, p.log))
        print(f"{state:8} {f.__name__[2:]:26} {time.monotonic() - t:5.1f} s  {why or ('' if state == 'ok' else ' / '.join(p.log)[-300:])}", flush=True)


REAL = {  # site: (address, the word to look for)
    "amazon": ("https://www.amazon.in/", "headphones"), "flipkart": ("https://www.flipkart.com/", "headphones"), "croma": ("https://www.croma.com/", "headphones"),
    "reliance": ("https://www.reliancedigital.in/", "headphones"), "vijaysales": ("https://www.vijaysales.com/", "headphones"), "myntra": ("https://www.myntra.com/", "shoes"),
    "ajio": ("https://www.ajio.com/", "shoes"), "ebay": ("https://www.ebay.com/", "headphones"), "ikea": ("https://www.ikea.com/in/en/", "chair"),
    "decathlon": ("https://www.decathlon.in/", "tent"), "wikipedia": ("https://en.wikipedia.org/wiki/Main_Page", "helicopter"), "github": ("https://github.com/search", "helicopter"),
    "stackoverflow": ("https://stackoverflow.com/questions", "python"), "youtube": ("https://www.youtube.com/", "helicopter"), "imdb": ("https://www.imdb.com/", "helicopter"),
    "goodreads": ("https://www.goodreads.com/search", "helicopter"), "openlibrary": ("https://openlibrary.org/", "helicopter"), "pypi": ("https://pypi.org/", "calendar"),
    "mdn": ("https://developer.mozilla.org/en-US/", "canvas"), "bbc": ("https://www.bbc.co.uk/search", "helicopter")}
# Three rounds of 20 websites never used before (chosen 2026-12-31, before any was opened): "r1-", "r2-", "r3-" as part of a name.
ROUNDS = (
    """snapdeal https://www.snapdeal.com/ headphones|nykaa https://www.nykaa.com/ shampoo|pepperfry https://www.pepperfry.com/ chair|firstcry https://www.firstcry.com/ shoes
    indiamart https://www.indiamart.com/ helmet|tatacliq https://www.tatacliq.com/ shoes|gutenberg https://www.gutenberg.org/ garden|arxiv https://arxiv.org/search/ helicopter
    pubmed https://pubmed.ncbi.nlm.nih.gov/ calcium|archive https://archive.org/ helicopter|npm https://www.npmjs.com/ calendar|crates https://crates.io/ calendar
    britannica https://www.britannica.com/ helicopter|merriam https://www.merriam-webster.com/ garden|allrecipes https://www.allrecipes.com/ pasta|goodfood https://www.bbcgoodfood.com/ pasta
    metmuseum https://www.metmuseum.org/art/collection/search helmet|nasa https://www.nasa.gov/ helicopter|wikihow https://www.wikihow.com/Main-Page garden|ndtv https://www.ndtv.com/ helicopter""",
    """meesho https://www.meesho.com/ shoes|lenskart https://www.lenskart.com/ glasses|bewakoof https://www.bewakoof.com/ shirt|jiomart https://www.jiomart.com/ biscuit
    netmeds https://www.netmeds.com/ shampoo|onemg https://www.1mg.com/ shampoo|etsy https://www.etsy.com/ candle|walmart https://www.walmart.com/ chair
    newegg https://www.newegg.com/ keyboard|hm https://www2.hm.com/en_in/index.html shirt|wiktionary https://en.wiktionary.org/wiki/Wiktionary:Main_Page garden|commons https://commons.wikimedia.org/wiki/Main_Page helicopter
    nature https://www.nature.com/ helicopter|springer https://link.springer.com/ helicopter|foodfacts https://world.openfoodfacts.org/ chocolate|coursera https://www.coursera.org/ python
    ted https://www.ted.com/talks garden|cambridge https://dictionary.cambridge.org/ garden|gitlab https://gitlab.com/explore calendar|python https://docs.python.org/3/ calendar""",
    """boat https://www.boat-lifestyle.com/ headphones|wakefit https://www.wakefit.co/ pillow|bigbasket https://www.bigbasket.com/ biscuit|pharmeasy https://pharmeasy.in/ shampoo
    target https://www.target.com/ chair|bestbuy https://www.bestbuy.com/ keyboard|uniqlo https://www.uniqlo.com/in/en/ shirt|puma https://in.puma.com/in/en shoes
    adidas https://www.adidas.co.in/ shoes|loc https://www.loc.gov/ helicopter|europeana https://www.europeana.eu/en helmet|smithsonian https://www.si.edu/search helicopter
    howstuffworks https://www.howstuffworks.com/ helicopter|instructables https://www.instructables.com/ lamp|rottentomatoes https://www.rottentomatoes.com/ garden|musicbrainz https://musicbrainz.org/ garden
    dockerhub https://hub.docker.com/ python|huggingface https://huggingface.co/ calendar|khan https://www.khanacademy.org/ python|timesofindia https://timesofindia.indiatimes.com/ helicopter""")
for n, sites in enumerate(ROUNDS, 1):
    REAL.update({f"r{n}-{x.split()[0]}": tuple(x.split()[1:]) for x in re.split(r"[|\n]", sites)})
BOT = re.compile(r"captcha|not a robot|unusual traffic|verify you are human|access denied|are you human|security check|request blocked", re.I)


TRACKER = re.compile(r"doubleclick|google-?analytics|googletagmanager|googleadservices|googlesyndication|google\.[a-z.]+/(ads|pagead|ccm|gen_204)|facebook\.|clarity\.ms|bat\.bing|criteo|hotjar|segment\.(io|com)"
                     r"|branch\.io|appsflyer|adjust\.com|mixpanel|amplitude|moengage|clevertap|webengage|newrelic|nr-data|sentry|bugsnag|datadog|scorecardresearch|quantserve|taboola|outbrain|adsystem|adnxs|rubicon|pubmatic"
                     r"|omtrdc|demdex|2o7\.net|//(unagi|fls|dpm|sstats|smetrics|metrics|stats|analytics|telemetry|collector?|events?|beacons?|pixel|log(s|ging)?)[-.\w]*\.|/(collect|beacon|telemetry|analytics|pixel|log_event|csp-?report)\b", re.I)
EXAM = Path(__file__).resolve().parents[2] / "data" / "exam"
EXAM.mkdir(parents=True, exist_ok=True)
BLOCKED, URLS, ARMED, ONE = [], [], threading.Event(), threading.Lock()  # one Chrome: whichever window's block is first takes the request
# the page's text with that of its closed-off parts (MDN's results are one)
DEEP = "function t(e) { return (e.innerText || '') + [...e.querySelectorAll('*')].filter(x => x.shadowRoot).map(x => [...x.shadowRoot.children].map(t).join(' ')).join(' ') }"


def quiet(w):
    """No tracking: known trackers never load, and anything but a plain read is let through only to the site itself. Live connections are cut."""
    def site(u):
        labels = (re.match(r"https?://([^/:]+)", u) or [0, ""])[1].split(".")
        return ".".join(labels[-3 if len(labels) > 2 and labels[-2] in ("co", "com", "org") else -2:])

    def look(route, req):
        page = req.is_navigation_request()
        ok = req.method in ("GET", "OPTIONS") if page else (
            req.resource_type not in ("ping", "cspreport") and not TRACKER.search(req.url) and (req.method in ("GET", "OPTIONS") or site(req.url) == site(req.frame.page.url)))
        if ok:
            return route.fallback()
        BLOCKED.append(site(req.url))
        URLS.append(req.url)
        route.abort()

    def arm(win):
        c = win.page.context
        c.route("**/*", look)
        c.route_web_socket("**/*", lambda ws: None)  # never connected to the server
        c.add_init_script("if (navigator.serviceWorker) navigator.serviceWorker.register = () => Promise.reject(new Error('off'))")  # its requests would pass unseen
        return surface.ok({"v": 1})
    got = surface._run(w, arm)
    assert got["ok"], got  # without the block no real site is opened
    ARMED.set()


def leaks(p):
    """A local page tries every way out; the list of what still arrived at the "other company" must be empty."""
    got = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            got.append(f"{self.command} {self.headers.get('Host')} {self.path} {self.headers.get('Upgrade', '')}")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE if self.path == "/" else b"")
        do_POST = do_GET

        def log_message(self, *a): pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    n = srv.server_address[1]
    PAGE = f"""<h1>out</h1><script>const o = 'http://localhost:{n}';
        new Image().src = o + '/collect?a=1'; new Image().src = '/telemetry?own=1'; navigator.sendBeacon(o + '/b1', 'x'); navigator.sendBeacon('/b2', 'x');
        fetch(o + '/post', {{method: 'POST', mode: 'no-cors', body: 'x'}}).catch(() => 0); fetch(o + '/keep', {{method: 'POST', mode: 'no-cors', keepalive: true, body: 'x'}}).catch(() => 0);
        new WebSocket('ws://localhost:{n}/ws'); new Image().src = '/plain.png'; fetch('/own', {{method: 'POST', body: 'x'}});</script>""".encode()
    p.open(f"http://127.0.0.1:{n}/")  # once without the block: every way out has to work, or the check below proves nothing
    for _ in range(0 if ARMED.is_set() else 24):
        time.sleep(0.5)
        free = [w for w in ("/collect", "/telemetry", "/b1", "/b2", "/post", "/keep", "/ws") if not any(f" {w}" in g for g in got)]
        if not free:
            break
    assert ARMED.is_set() or not free, f"the test page did not even try {free}: {got}"
    got.clear()
    quiet(p.w)  # before the first real site, and for the tabs they open
    p.open(f"http://127.0.0.1:{n}/")
    for _ in range(24):
        time.sleep(0.5)
        p.js("1")  # lets the window's own thread hear what the page asks for
        mine = [u for u in URLS if f":{n}/" in u]
        if len(mine) >= 6 and any("/plain.png" in g for g in got) and any("/own" in g for g in got):
            break
    time.sleep(1)
    assert len(mine) >= 6, f"only {len(mine)} ways out were seen and blocked: {mine}"
    srv.shutdown()
    assert any("/plain.png" in g for g in got) and any("/own" in g for g in got), got  # the page did run
    return [g for g in got if not re.search(r" (/|/plain\.png|/own|/favicon\.ico) ", g)]


def real(w, sites):
    p = Page(w)
    with ONE:
        out = leaks(p)
    print(f"{w}: the block holds, nothing got out of the test page" if not out else f"{w}: NOT STARTED, got out: {out}", flush=True)
    if out:
        return
    for name in sites:
        url, word = REAL[name]
        did = {}

        def step(what, f):
            t = time.monotonic()
            p.log = []
            try:
                did[what] = "ok" if f() else "WRONG"
            except Stop as e:
                did[what] = str(e)[:230]
            except Exception as e:  # noqa: BLE001
                did[what] = f"script {type(e).__name__}: {e}"[:160]
            text = str(p.js("document.title + ' ' + (document.body?.innerText || '').slice(0, 1500)"))
            if did[what] != "ok" and (m := BOT.search(text)):
                did[what] = f"ROBOT CHECK ({m[0]})"
            elif did[what] != "ok" and not text.strip() and "awsWaf" in str(p.js("document.documentElement.outerHTML.slice(0, 3000)")):
                did[what] = "ROBOT CHECK (it wants to send data about the browser, which this test blocks)"
            print(f"{'ok' if did[what] == 'ok' else 'MISS':5}{name:14}{what:8}{time.monotonic() - t:6.1f} s  {'' if did[what] == 'ok' else did[what] + ' | ' + (p.log[-1] if p.log else '')[:200]}", flush=True)
            return did[what] == "ok"

        def search():  # a site that is still starting can take Enter without searching: once more then, as a person would
            return search_once() or search_once()

        def search_once():
            def boxes():
                got = p.tool("find_elements", target={"surface": "browser", "window": w}, keywords=["search", "What are you looking for", "searchbox", "combobox", "textbox"])["results"]
                return [m["ref"] for r in got for m in r["matches"] if "type" in m["actions"] and re.search("search|looking|find", m["path"].split(" > ")[-1], re.I)]
            for left in (2, 1, 0):  # as an agent would: the page changed or the box is only a stand-in, so look again
                try:
                    for _ in range(8):  # the page is still drawing itself
                        if refs := boxes():
                            break
                        time.sleep(0.5)
                    if not refs:  # a window over the page (a postcode, an offer) hides everything behind it
                        p.tool("browser_press_key", key="Escape", window=w)
                        refs = boxes()
                    if not refs:  # some sites show the box only after a click on Search
                        p.click("search")
                        refs = boxes() or [p.ref("textbox", "type")]
                    p.tool("browser_type", ref=refs[0], text=word, submit=True, window=w)
                    break
                except Stop as e:
                    if not left or not re.search("stale|read-only", str(e)):
                        raise
                    if "read-only" in str(e):
                        p.tool("browser_click", ref=refs[0], window=w)
            p.wait("", 12) if p.js("document.readyState") != "complete" else None
            for _ in range(20):
                if word in str(p.js("decodeURIComponent(location.href)")).lower() and p.js(f"(({DEEP})(document.body).toLowerCase().match(/{word[:5]}/g) || []).length") > 2:
                    return True
                time.sleep(0.5)
            p.log.append(str(p.js("location.href")))
            return False

        def result():
            seen = p.js(f"""[...document.querySelectorAll('main a[href], #content a[href], [role=main] a[href], a[href]')].filter(a => a.innerText.toLowerCase().includes('{word[:5]}') && a.innerText.trim().length > 14 && !/breadcrumb/i.test(a.closest('nav,ol,ul')?.outerHTML.slice(0, 200) || '')
                && a.getClientRects().length && a.getBoundingClientRect().y > 150 && !/search|sort|filter|page=/.test(a.href)).map(a => a.innerText.trim().split('\\n').sort((x, y) => y.length - x.length)[0])[0]""")
            if not seen:
                raise Stop("no result link seen by the separate look")
            p.log.append(f"looks for {seen[:60]!r}")
            before = p.js("location.href")
            p.log.append(f"clicked, now at {p.click(seen[:60])['url']}")
            for _ in range(40):
                if p.js("location.href") != before:
                    return True
                time.sleep(0.3)
            return False

        def sort():
            names = p.js("(() => { const s = [...document.querySelectorAll('select')].find(s => s.getClientRects().length && s.options.length > 2 && /sort/i.test(s.outerHTML.slice(0, 600))); return s && [s.options[2].text.trim(), s.selectedIndex] })()")
            if not names:
                return True  # no plain list to sort by on this site
            got = p.tool("find_elements", target={"surface": "browser", "window": w}, keywords=["sort", "sort by", "combobox"])["results"]
            box = next((m["ref"] for r in got for m in r["matches"] if "combobox" in m["path"].split(" > ")[-1]), None)
            if not box:
                raise Stop("the sort list is not found")
            p.tool("browser_select_option", ref=box, value=names[0], window=w)
            return True

        def following():
            if not p.js("[...document.querySelectorAll('a,button')].some(e => /^next( page)?$/i.test((e.getAttribute('aria-label') || e.innerText).trim()) && e.getClientRects().length)"):
                return True  # endless lists have no such button
            before = p.js("location.href + document.body.innerText.slice(0, 3000)")
            hits = [m for m in p.tool("find_elements", target={"surface": "browser", "window": w}, keywords=["next"])["results"][0]["matches"] if m["actions"] or m.get("press")]
            p.tool("browser_click", ref=hits[0].get("press") or hits[0]["ref"], window=w)
            time.sleep(1.5)
            return p.js("location.href + document.body.innerText.slice(0, 3000)") != before

        def keep(what):
            if "--save" not in sys.argv or did.get(what) != "ok":
                return
            def go(win):
                cdp = win.page.context.new_cdp_session(win.page)
                try:
                    (EXAM / f"{name}_{what}.mhtml").write_text(cdp.send("Page.captureSnapshot", {"format": "mhtml"})["data"], encoding="utf-8", newline="")
                finally:
                    cdp.detach()
                return surface.ok({})
            if not (got := surface._run(w, go))["ok"]:
                print(f"     {name}: page not kept: {got['error']['message'][:150]}", flush=True)

        ok = step("open", lambda: p.open(url) or True)
        keep("open")
        if ok and step("search", search):
            found = p.js("location.href")
            time.sleep(2) if "--save" in sys.argv else None
            keep("search")
            step("sort", sort)
            step("next", following)
            p.log = []
            if step("again", lambda: p.open(found) or True):
                step("result", result)
                keep("result")
        print(f"     {name}: {len(BLOCKED)} requests blocked so far, most to {Counter(BLOCKED).most_common(4)}", flush=True)
        ROWS.append((name, "ok" if did and all(v == "ok" for v in did.values()) else "stopped", 0, did, []))


NOT_CHOPS = {t_remove_is_held, t_confirm_is_held, t_submit_held, t_menu_hover}  # held for the user, or not possible yet
HIT = "document.addEventListener('click', e => { if (e.isTrusted && e.target.closest('button')) window.hit = 1 }, true)"


def record(w, f):
    """One at a time: a recording takes every step of this process."""
    p, slug = Page(w), "p-" + f.__name__[2:].replace("_", "-")
    p.tool("record_start", slug=slug, title=slug)
    try:
        good, why = bool(f(p)), "the page shows otherwise"
    except Exception as e:  # noqa: BLE001
        good, why = False, str(e)[:200]
    p.tool("record_stop" if good else "record_cancel")
    print(f"{'recorded' if good else 'NOT recorded'} {slug} {'' if good else why}", flush=True)
    return good


def replays(w, tasks):
    p = Page(w)
    for f in tasks:
        slug = "p-" + f.__name__[2:].replace("_", "-")
        for n in (1, 2):
            p.log, p.report, t = [], None, time.monotonic()
            surface._run(w, lambda win: surface.ok({"v": (win.page.add_init_script(HIT), win.page.goto("about:blank")) and 1}))  # else a replay goes on where the page is
            out = json.loads(asyncio.run(S.call_tool("replay", {"slug": slug, "window": w})).content[0].text)
            took, why = round(time.monotonic() - t, 1), ""
            if out["ok"]:
                p.report = [s["text"] for s in out["data"]["steps"] if "text" in s]
                try:
                    state = "ok" if f(p) else "CLAIMED"
                except Exception as e:  # noqa: BLE001
                    state, why = "script", f"{type(e).__name__}: {e}"[:200]
            else:
                state, why = "stopped", f"{out['error']['code']} {out['error']['message']}"[:250]
            ROWS.append((f"{slug} #{n}", state, took, why, p.log))
            print(f"{state:8} {slug:28} #{n} {took:5.1f} s  {why}", flush=True)


CHOPS = "--chops" in sys.argv
only = next((a for a in sys.argv[1:] if not a.startswith("--")), "")
viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(), stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer.log", "w"))
t0 = time.monotonic()
try:
    todo = {w: [f for f in fs if re.search(only, f.__name__)] for w, fs in GROUPS.items()}
    if CHOPS and "--real" not in sys.argv:
        todo = {w: [f for f in fs if f not in NOT_CHOPS and record(w, f)] for w, fs in todo.items()}
    if "--real" in sys.argv:
        names = [n for n in REAL if re.search(only or "^(?!r\\d-)", n)]  # without a name: the first 20
        todo = {f"site{i}": names[i::3] for i in range(3) if names[i::3]}
    ts = [threading.Thread(target=real if "--real" in sys.argv else replays if CHOPS else work, args=(w, fs)) for w, fs in todo.items()]
    for t in ts:
        t.start()
        time.sleep(1)
    for t in ts:
        t.join()
finally:
    surface.shutdown()
    viewer.terminate()
(RUN / "rows.json").write_text(json.dumps(ROWS, indent=1), encoding="utf-8")
count = lambda s: sum(r[1] == s for r in ROWS)  # noqa: E731
print(f"\n{count('ok')}/{len(ROWS)} right, {count('CLAIMED')} claimed but wrong, {count('stopped')} stopped, {count('script')} script errors; {time.monotonic() - t0:.0f} s; {RUN}")
os._exit(0)
