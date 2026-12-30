"""Small tasks on public practice sites, made for testing tools: no AI, no account, nothing submitted (nobody approves).

Every task goes through the MCP tools; whether it worked is read from the page itself with a separate look, never taken from
the tool's own answer. "claimed" = a tool said ok and the page shows otherwise: the worst kind of failure.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_practice_sites.py [part of a task's name] [--chops]   (cwd = chopper/; the app: http://127.0.0.1:8807)
--chops: every task that worked is recorded as a Chop, then replayed twice without AI and judged from the page again.
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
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
        hits = [m for r in got for m in r["matches"] if not action or action in m["actions"]]
        if len(hits) <= nth:
            self.log.append(f"not found: {name} ({action}); page: {str(self.js('document.body?.innerText'))[:150]!r}")
            raise Stop(self.log[-1])
        return hits[nth]["ref"]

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
    if CHOPS:
        todo = {w: [f for f in fs if f not in NOT_CHOPS and record(w, f)] for w, fs in todo.items()}
    ts = [threading.Thread(target=replays if CHOPS else work, args=(w, fs)) for w, fs in todo.items()]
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
