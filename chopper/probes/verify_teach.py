"""B15 teach mode: a task done by hand in a Chopper browser window becomes a Chop that replays with new inputs.

The probe plays the user with real (trusted) mouse and keyboard input on a local order page: types a customer and a
city, types a password, clicks "Add order", follows a link, then loads a URL as if typed in the address bar. The taught
steps are saved with customer and city as inputs and replayed twice through the MCP tool layer with other values;
the local server records what each run sent.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_teach.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_teach")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_GUARD_ENABLED="false",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_VIEWER_PORT="8806", CHOPPER_TASKS_OPEN_VIEWER="false")
PORT = 8806
from chopper.db.store import SqliteChopStore  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402
from chopper.trajectory import teach  # noqa: E402
from chopper.viewer import server as viewer  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

PAGE = """<!doctype html><title>Orders</title><h1>New order</h1>
<label>Customer name <input id=n></label> <label>City <input id=c></label>
<label>Password <input id=p type=password></label>
<button onclick="fetch('/order?name='+encodeURIComponent(n.value)+'&city='+encodeURIComponent(c.value));
 document.getElementById('o').textContent='Added '+n.value">Add order</button>
<p id=o></p><a href="help.html">Help</a>"""
SEEN: list[str] = []
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        SEEN.append(self.path)
        return super().do_GET()

    def log_message(self, *a):
        pass


def user(fn):
    """The 'user' acting in the teach window: Playwright input is trusted, like a person's."""
    return surface._run("teach", lambda w: (fn(w.page), {"ok": True})[1])


async def main():
    web = RUN / "web"
    web.mkdir()
    (web / "index.html").write_text(PAGE, encoding="utf-8")
    (web / "help.html").write_text("<!doctype html><title>Help</title><p>Help page</p>", encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(web)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    s = build_server()
    try:
        out = teach.start(f"{base}/index.html")
        check("1 teaching starts on the page", out.get("ok") and out["active"] and len(out["steps"]) == 1)
        user(lambda p: (p.click("#n"), p.keyboard.type("Asha Rao")))
        user(lambda p: (p.click("#c"), p.keyboard.type("Pune")))
        user(lambda p: (p.click("#p"), p.keyboard.type("not-a-secret")))
        user(lambda p: p.click("text=Add order"))
        user(lambda p: p.wait_for_timeout(500))
        user(lambda p: p.click("text=Help"))
        user(lambda p: p.wait_for_timeout(500))
        time.sleep(3.5)
        user(lambda p: p.goto(f"{base}/index.html?again"))  # as if typed in the address bar
        user(lambda p: p.wait_for_timeout(500))
        st = teach.stop()
        steps = [(x["tool"], x["label"], x["text"]) for x in st["steps"]]
        print(json.dumps(st, indent=1))
        check(f"2 the steps are the user's actions in order, the password is not recorded ({steps})",
              [x[0] for x in steps] == ["browser_navigate", "browser_type", "browser_type", "browser_click",
                                        "browser_click", "browser_navigate"]
              and steps[1][1:] == ('textbox "Customer name"', "Asha Rao") and steps[2][1:] == ('textbox "City"', "Pune")
              and steps[3][1] == 'button "Add order"' and steps[4][1] == 'link "Help"'
              and "not-a-secret" not in json.dumps(st) and st["notes"] and not any(x["unsure"] for x in st["steps"]))
        check("3 the taught order reached the page once", sum("/order?name=Asha" in x for x in SEEN) == 1)

        store = SqliteChopStore()
        bad = None
        try:
            teach.save(store, " !? ", "", {})
        except ValueError as exc:
            bad = str(exc)
        saved = teach.save(store, "Teach order", "Taught: add an order", {"1": "Customer", "2": "city"})
        check(f"4 saved as a Chop with two inputs, an empty name refused, 'Teach order' taken ({saved}, {bad})",
              saved["ok"] and saved["params"] == ["city", "customer"] and bad)
        with sqlite3.connect(RUN / "chopper.db") as db:
            by = db.execute("SELECT created_by FROM chop_version").fetchall()
        check("5 the version is marked as made by a person", by == [("human",)])

        SEEN.clear()
        results = []
        for cust, city in (("Ravi Kumar", "Delhi"), ("Meera Iyer", "Chennai")):
            r = json.loads((await s.call_tool("replay", {"slug": "teach-order",
                                                           "params": {"customer": cust, "city": city}})).content[0].text)
            print(json.dumps(r)[:600])
            results.append(r["ok"] and r["data"]["state"] == "completed")
        orders = [x for x in SEEN if x.startswith("/order")]
        check(f"6 two replays with new inputs completed, 0 model calls, each sent its own order ({orders})",
              all(results) and len(orders) == 2 and "Ravi%20Kumar" in orders[0] and "Delhi" in orders[0]
              and "Meera%20Iyer" in orders[1] and "Chennai" in orders[1]
              and sum(x == "/help.html" for x in SEEN) == 2 and sum(x == "/index.html?again" for x in SEEN) == 2)
        r = json.loads((await s.call_tool("replay", {"slug": "teach-order"})).content[0].text)
        check("7 a replay without the inputs is refused", not r["ok"] and r["error"]["details"]["missing"] == ["city", "customer"])

        threading.Thread(target=viewer.main, daemon=True).start()  # Mission Control in this process: its teach window is ours
        await asyncio.sleep(2)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            mc = await b.new_page(viewport={"width": 1500, "height": 950})
            await mc.goto(f"http://127.0.0.1:{PORT}/")
            await mc.click("#nav-teach")  # the Teach view on the rail
            await mc.fill("#teachbody input", f"{base}/index.html")
            await mc.click("#teachbody button")
            await mc.wait_for_function("document.getElementById('teachstate').textContent.includes('watching')", timeout=30000)
            user(lambda p: (p.click("#n"), p.keyboard.type("Kiran Das")))
            user(lambda p: p.click("text=Add order"))
            await mc.wait_for_function("document.querySelectorAll('#teachbody li').length >= 3", timeout=10000)
            live = await mc.inner_text("#teachbody")
            await mc.screenshot(path=str(RUN / "teach_watching.png"))
            await mc.click("text=Stop teaching")
            await mc.wait_for_selector("#teachbody input[type=checkbox]")
            await mc.check("#teachbody input[type=checkbox]")
            await mc.fill("#teachbody .p input:not([type=checkbox])", "customer")
            await mc.fill("[aria-label='Chop name']", "UI order")
            await mc.fill("[aria-label='Chop title']", "Add an order (taught in Mission Control)")
            await mc.screenshot(path=str(RUN / "teach_save.png"))
            during = await mc.evaluate("""() => {const b = [...document.querySelectorAll('#teachbody button')].find(x => x.textContent === 'Save Chop');
                b.click(); b.click(); return b.textContent + '|' + document.querySelector('#teachbody [role=status]').textContent}""")  # an impatient double click
            await mc.wait_for_selector("#teachbody >> text=Saved", timeout=10000)
            saved_note = await mc.inner_text("#teachbody")
            await b.close()
        with sqlite3.connect(RUN / "chopper.db") as db:
            made = db.execute("SELECT count(*) FROM chop_version v JOIN chop c ON c.id = v.chop_id WHERE c.slug = 'ui-order'").fetchone()[0]
        check(f"9 Save shows that it is working, and pressed twice it saves once ({during!r}, {made} version)", during.startswith("Saving") and made == 1)
        both = []
        with teach._S.lock:
            teach._S.steps = [{"tool": "browser_navigate", "inputs": {"url": base, "window": "teach"}, "label": base, "unsure": False}]
        def press():
            try:
                both.append(teach.save(SqliteChopStore(), "twice", "", {})["ok"])
            except ValueError as exc:
                both.append(str(exc))
        ts = [threading.Thread(target=press) for _ in range(4)]
        [x.start() for x in ts], [x.join() for x in ts]
        check(f"10 four saves at the same moment make one Chop ({both})", both.count(True) == 1 and both.count("nothing taught yet") == 3)
        r = json.loads((await s.call_tool("replay", {"slug": "ui-order", "params": {"customer": "Zoya Khan"}})).content[0].text)
        check(f"8 Mission Control: Teach, live steps, Stop, tick an input, Save; the Chop replays with a new value "
              f"({live!r}, {saved_note!r})", 'type "Kiran Das" into textbox "Customer name"' in live
              and 'click button "Add order"' in live and "inputs customer" in saved_note
              and r["ok"] and any("Zoya%20Khan" in x for x in SEEN))
    finally:
        teach.discard()
        surface.shutdown()
        httpd.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
