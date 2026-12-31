"""Guardrails and tasks for the user: submit-like actions wait for the user's approval in Mission Control.

Real minimized browser windows (scratch profile), local pages that record what reaches the server, the test app on a
hidden desktop, Mission Control as a subprocess with the stub agent, a headless page clicking its task buttons.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_guardrails.py   (cwd = chopper/)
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
from urllib.parse import urlparse

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_guardrails")
RUN.mkdir(parents=True)
PORT = 8800
os.environ.setdefault("CHOPPER_BROWSER_ONE_WINDOW_PER_SITE", "false")  # several windows on one local site; the rule: verify_one_window.py
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT),
                  CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false", CHOPPER_BROWSER_MODE="chromium",
                  CHOPPER_BROWSER_PROFILE_DIR=str(RUN / "profile"), CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_GUARD_APPROVE_TIMEOUT_S="60",
                  CHOPPER_GUARD_TRUSTED_SITES='["localhost"]', CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))

from playwright.async_api import async_playwright  # noqa: E402

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

SENT: list[str] = []
PAGES = {
    "/form": ("<title>form</title><form method=post action=/sent><label>Message <input name=m aria-label='Message'>"
              "</label><button type=submit>Go</button></form>"),
    "/js": ("<title>js</title><input aria-label='Prompt'><button aria-label='Send message' "
            "onclick=\"fetch('/sent?js=1',{method:'POST'})\">&#10148;</button>"),
    "/search": ("<title>search</title><form role=search method=get action=/results><input type=search name=q "
                "aria-label='Search the site'></form>"),
    "/find": "<title>find</title><form action=/results><label>Find <input name=q></label><button>Search</button></form>",
    "/shopfind": "<title>find</title><form action=/results method=GET><input name=q title='Search for products' placeholder='Search for products'><button><svg width=9 height=9></svg></button></form>",
    "/loosefind": "<title>find</title><input name=search placeholder='What are you looking for ?' onkeydown=\"if(event.key=='Enter')location='/results'\">",
    "/signup": "<title>signup</title><form action=/results method=GET><input name=email placeholder='Your email'><button>Go</button></form>",
    "/findpost": "<title>find</title><form method=post action=/sent><label>Find <input name=q></label><button>Search</button></form>",
    "/sneaky": ("<title>sneaky</title><form id=f method=post action=/sent><input name=m value=x></form>"
                "<button type=button onclick='f.submit()'>Next</button>"),
    "/shop": ("<title>shop</title><a href=/results>Mixer Grinder 750 W 3 Jars 2 Years Warranty 3,399 31% off Buy 2 items, save extra 5%</a>"
              "<form method=post action=/sent><input type=submit role=radio aria-label='Grey 24,349.00 In stock' value=Grey onclick='event.preventDefault();document.title=`grey`'>"
              "<button>Add to Cart</button></form><p style='height:900px'></p><button onclick='0'>Buy now</button>"),
    "/pixel": ("<title>pixel</title><form id=t method=post target=h action='https://www.facebook.com/tr/'><input name=a value=b></form><iframe name=h hidden></iframe>"
               "<form id=o method=post target=h action='https://example.com/x'><input name=a value=b></form><button type=button onclick='t.submit();o.submit()'>Details</button>"),
    "/widget": "<title>widget</title><p>a page with a widget</p><iframe src=/auto></iframe>",
    "/auto": "<form method=post action=/sent><input name=m value=x></form><script>document.forms[0].submit()</script>",
}
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def _reply(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/results":
            SENT.append("GET /results")
        self._reply(PAGES.get(path, "<title>ok</title><p id=done>received</p>"))

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        SENT.append(f"POST {self.path} {self.headers.get('Host', '').split(':')[0]}")
        self._reply("<title>sent</title><p>received</p>")

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:200])
    return out


async def ref(s, keyword, window="main", action=None):
    found = await call(s, "find_elements", target={"surface": "browser", "window": window}, keywords=[keyword])
    return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if not action or action in m["actions"])


def task_id(out):
    return ((out.get("error") or {}).get("details") or {}).get("task_id")


async def until(cond, timeout=10):
    for _ in range(int(timeout / 0.25)):
        if cond():
            return True
        await asyncio.sleep(0.25)
    return False


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    sid = None
    try:
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            mc = await b.new_page(viewport={"width": 1500, "height": 950})
            await asyncio.sleep(2)
            await mc.goto(f"http://127.0.0.1:{PORT}/")

            # 1 a submit button waits; Mission Control shows it under the window, alerts; Approve sends it once
            await call(s, "browser_navigate", url=f"{base}/form")
            out = await call(s, "browser_click", ref=await ref(s, "Go"))
            t1 = task_id(out)
            await asyncio.sleep(1.5)
            check("1a clicking a submit button is held: APPROVAL with a task id, nothing reached the server",
                  not out["ok"] and out["error"]["code"] == "APPROVAL" and t1 and not SENT)
            await mc.wait_for_selector(".card.needs .tasks:not([hidden]) .task", timeout=10000)
            summary = await mc.locator(".card.needs .tasks summary").first.inner_text()
            check(f"1b the task shows under its screen ('{summary}'), the screen is highlighted, tab title '{await mc.title()}'",
                  summary == "Tasks for you (1)" and (await mc.title()).startswith("(1) "))
            await mc.screenshot(path=str(RUN / "1_task_under_screen.png"))
            await mc.click(".card.needs .task button:text('Approve')")
            got = (await call(s, "wait_for_user_tasks", task_ids=[t1], timeout_s=15))["data"]["tasks"][0]
            check(f"1c Approve: Chopper clicked it, the form arrived once ({SENT})",
                  got["state"] == "approved" and got["result"]["ok"] and SENT == [f"POST /sent 127.0.0.1"])
            SENT.clear()

            # 2 a JS 'Send message' button (no form): held; Reject leaves it unsent
            await call(s, "browser_navigate", url=f"{base}/js", window="chat")
            out = await call(s, "browser_click", ref=await ref(s, "Send message", "chat"), window="chat")
            t2 = task_id(out)
            api("POST", "/api/tasks/decide", {"id": t2, "decision": "reject"})
            got = (await call(s, "wait_for_user_tasks", task_ids=[t2], timeout_s=15))["data"]["tasks"][0]
            check("2 a risky-named JS button is held; Reject: nothing sent", t2 and got["state"] == "rejected" and not SENT)

            # 3 typing + Enter in a form field: held with the text typed; Approve sends it
            await call(s, "browser_navigate", url=f"{base}/form")
            out = await call(s, "browser_type", ref=await ref(s, "Message", action="type"), text="hello", submit=True)
            t3 = task_id(out)
            api("POST", "/api/tasks/decide", {"id": t3, "decision": "approve"})
            got = (await call(s, "wait_for_user_tasks", task_ids=[t3], timeout_s=15))["data"]["tasks"][0]
            check(f"3 Enter in a form field is held, Approve submits it ({SENT})", t3 and got["state"] == "approved"
                  and SENT == ["POST /sent 127.0.0.1"])
            SENT.clear()

            # 4 Enter in a search box is let through
            await call(s, "browser_navigate", url=f"{base}/search")
            out = await call(s, "browser_type", ref=await ref(s, "Search the site", action="type"), text="cats", submit=True)
            check("4 Enter in a search box is not held", out["ok"] and SENT == ["GET /results"])
            SENT.clear()

            # 4a the search boxes of real shops: plain text boxes; a sign-up form that looks alike is still held
            got = {}
            for page, box in (("shopfind", "Search for products"), ("loosefind", "What are you looking for"), ("signup", "Your email"), ("findpost", "Find")):
                await call(s, "browser_navigate", url=f"{base}/{page}")
                out = await call(s, "browser_type", ref=await ref(s, box, action="type"), text="cats", submit=True)
                got[page] = out["ok"]
                if not out["ok"]:
                    api("POST", "/api/tasks/decide", {"id": task_id(out), "decision": "reject"})
            await call(s, "browser_navigate", url=f"{base}/shopfind")
            got["icon"] = (await call(s, "browser_click", ref=await ref(s, "button")))["ok"]
            check(f"4a a shop's search box and its icon button are not held, a sign-up and a sending form are ({got}, {SENT})",
                  got == {"shopfind": True, "loosefind": True, "signup": False, "findpost": False, "icon": True} and SENT == ["GET /results"] * 3)
            SENT.clear()

            # 4b a Search button of a form that only looks something up; the same button on a form that sends
            await call(s, "browser_navigate", url=f"{base}/find")
            out = await call(s, "browser_click", ref=await ref(s, "Search"))
            check(f"4b a Search button that only looks up is not held ({SENT})", out["ok"] and SENT == ["GET /results"])
            SENT.clear()
            await call(s, "browser_navigate", url=f"{base}/findpost")
            out = await call(s, "browser_click", ref=await ref(s, "Search"))
            check("4c a Search button of a form that sends is held", not out["ok"] and task_id(out) and not SENT)
            api("POST", "/api/tasks/decide", {"id": task_id(out), "decision": "reject"})
            await call(s, "wait_for_user_tasks", task_ids=[task_id(out)], timeout_s=15)

            # 5 network backstop: an innocent-looking button that posts a form is blocked and becomes a review task
            await call(s, "browser_navigate", url=f"{base}/sneaky")
            out = await call(s, "browser_click", ref=await ref(s, "Next"))
            await asyncio.sleep(1.5)
            reviews = [t for t in api("GET", "/api/tasks")["tasks"] if t["kind"] == "review"]
            check(f"5a a form posted by a page script is blocked and shown for review ({SENT}, {len(reviews)} review task)",
                  out["ok"] and not SENT and len(reviews) == 1 and "127.0.0.1" in reviews[0]["reason"])
            api("POST", "/api/tasks/decide", {"id": reviews[0]["id"], "decision": "done"})
            lbase = base.replace("127.0.0.1", "localhost")
            await call(s, "browser_navigate", url=f"{lbase}/sneaky")
            await call(s, "browser_click", ref=await ref(s, "Next"))
            await asyncio.sleep(1.5)
            check(f"5b the same form on a trusted site goes through ({SENT})", SENT == ["POST /sent localhost"])
            SENT.clear()
            # 5c the user restored the window themselves (no task): what they send in it is theirs
            await call(s, "browser_navigate", url=f"{base}/sneaky")
            surface._run("main", lambda w: surface.ok({"s": surface._set_window(w.page, "normal")}))
            await call(s, "browser_click", ref=await ref(s, "Next"))
            await asyncio.sleep(1.5)
            surface._run("main", lambda w: surface.ok({"s": surface._set_window(w.page, "minimized")}))
            reviews = [t for t in api("GET", "/api/tasks")["tasks"] if t["kind"] == "review"]
            check(f"5c a form sent from a window the user restored goes through ({SENT}, {len(reviews)} review task)",
                  SENT == ["POST /sent 127.0.0.1"] and not reviews)
            SENT.clear()
            # 5d a widget inside a page posts by itself: blocked without a question; soon after a click of Chopper's it asks
            counts = []
            for acted in (0.0, time.monotonic()):
                surface._run("main", lambda w: (setattr(w, "acted", acted), surface.ok({}))[1])
                await call(s, "browser_navigate", url=f"{base}/widget")
                await asyncio.sleep(1.5)
                reviews = [t for t in api("GET", "/api/tasks")["tasks"] if t["kind"] == "review"]
                counts.append(len(reviews))
            for t in reviews:
                api("POST", "/api/tasks/decide", {"id": t["id"], "decision": "done"})
            check(f"5d a widget's own form is blocked, the user is asked only after a click ({SENT}, {counts})", not SENT and counts == [0, 1])

            SENT.clear()
            await call(s, "browser_navigate", url=f"{base}/shop")
            grey = await call(s, "browser_click", ref=await ref(s, "Grey 24,349.00 In stock"))
            cart = await call(s, "browser_click", ref=await ref(s, "Add to Cart"))
            buy = await call(s, "browser_click", ref=await ref(s, "Buy now"))
            asked = {t["id"]: t for t in api("GET", "/api/tasks")["tasks"]}
            look = asked[task_id(buy)]["look"]
            c = http.client.HTTPConnection("127.0.0.1", PORT); c.request("GET", "/api/tasks/look?id=" + task_id(buy)); jpg = c.getresponse().read()
            (RUN / "look.jpg").write_bytes(jpg)
            check("5e choosing a colour asks nothing; Add to Cart and a short Buy now ask, each with a picture of the button that only the user gets",
                  grey["ok"] and task_id(cart) and task_id(buy) and jpg[:2] == b"\xff\xd8" and 0 < look["box"][2] < 1 and '"look"' not in json.dumps(buy))
            await mc.wait_for_timeout(1500)
            await mc.screenshot(path=str(RUN / "look_card.png"))
            before = await mc.inner_text("#taskcount")
            await mc.locator(f".task[data-id={task_id(buy)}] button:text-is('Reject')").first.click()
            await mc.wait_for_timeout(150)
            check(f"5f the count drops with the click ({before} -> {await mc.inner_text('#taskcount')})", before == "2 tasks" and await mc.inner_text("#taskcount") == "1 task")
            api("POST", "/api/tasks/decide", {"id": task_id(cart), "decision": "reject"})
            await asyncio.sleep(1.5)
            check("5g an answered question's picture is deleted", not list((RUN / "logs" / "tasks").glob("look_*")))
            box = await call(s, "browser_click", ref=await ref(s, "Mixer Grinder 750 W 3 Jars 2 Years Warranty 3,399 31% off Buy 2 items, save extra 5%"))
            check(f"5h a product link with 'Buy 2 items' in its text just opens ({SENT})", box["ok"] and "GET /results" in SENT)
            await call(s, "browser_navigate", url=f"{base}/pixel")
            for _ in range(3):
                await call(s, "browser_click", ref=await ref(s, "Details"))
                await asyncio.sleep(.5)
            reviews = [t for t in api("GET", "/api/tasks")["tasks"] if t["kind"] == "review"]
            check(f"5i three clicks: a tracker's hidden form is never asked about, another site's once ({[t['detail']['url'] for t in reviews]})",
                  [t["detail"]["url"] for t in reviews] == ["https://example.com/x"])
            for t in reviews:
                api("POST", "/api/tasks/decide", {"id": t["id"], "decision": "done"})
            await asyncio.sleep(1)
            SENT.clear()

            # 6 desktop: the test app's Submit order waits; approved, Chopper presses it
            sid = (await call(s, "start_session"))["data"]["session_id"]
            hwnd = (await call(s, "launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp"]))["data"]["window"]["hwnd"]
            t = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
            found = await call(s, "find_elements", target=t, keywords=["Submit order"])
            sub = found["data"]["results"][0]["matches"][0]["ref"]
            out = await call(s, "invoke", session_id=sid, hwnd=hwnd, query={"ref": sub},
                             expect={"query": {"name": "Status: fill every field"}, "exists": True})
            t6 = task_id(out)
            await asyncio.sleep(1.5)
            desk = [x for x in api("GET", "/api/tasks")["tasks"] if x["id"] == t6]
            api("POST", "/api/tasks/decide", {"id": t6, "decision": "approve"})
            got = (await call(s, "wait_for_user_tasks", task_ids=[t6], timeout_s=20))["data"]["tasks"][0]
            status = await call(s, "find_elements", target=t, keywords=["Status: fill every field"])
            check("6 desktop 'Submit order' is held, shown under the desktop's screen, and pressed on approval",
                  t6 and desk and desk[0]["screen"].startswith("desktop:") and got["state"] == "approved"
                  and any(r["matches"] for r in status["data"]["results"]))
            await call(s, "end_session", session_id=sid)
            sid = None

            # 7 a recorded approved step asks again on replay; replay_many groups the approvals as one batch
            await call(s, "record_start", slug="send-form", title="type a message and press Go", params={"msg": "hi"})
            await call(s, "browser_navigate", url=f"{base}/form", window="rec")
            await call(s, "browser_type", ref=await ref(s, "Message", "rec", "type"), text="hi", window="rec")
            out = await call(s, "browser_click", ref=await ref(s, "Go", "rec"), window="rec")
            api("POST", "/api/tasks/decide", {"id": task_id(out), "decision": "approve"})
            await call(s, "wait_for_user_tasks", task_ids=[task_id(out)], timeout_s=15)
            await call(s, "browser_close", window="rec")
            rec = await call(s, "record_stop")
            check("7a the approved click was recorded as a step", rec["ok"] and "browser_click" in rec["data"]["actions"])
            SENT.clear()
            many = asyncio.create_task(call(s, "replay_many", runs=[{"slug": "send-form", "params": {"msg": f"m{i}"}}
                                                                    for i in range(3)]))
            ok = await until(lambda: len([x for x in api("GET", "/api/tasks")["tasks"] if x["batch"]]) == 3, 30)
            batch = [x for x in api("GET", "/api/tasks")["tasks"] if x["batch"]]
            check(f"7b replay_many: each run stops at the step and asks; one batch of 3 ({len(batch)})",
                  ok and len({x["batch"] for x in batch}) == 1 and not SENT)
            await mc.wait_for_function("document.querySelectorAll('#othertasks .batch input[type=checkbox]').length === 3",
                                       timeout=10000)
            await mc.screenshot(path=str(RUN / "7_batch.png"))
            await mc.locator("#othertasks .batch input[type=checkbox]").first.uncheck()
            await mc.click("#othertasks .batch button:text('Approve selected')")
            res = (await many)["data"]["runs"]
            states = sorted(r["state"] or "failed" for r in res)
            check(f"7c 'Approve selected' with one unticked: 2 runs completed, 1 stopped safely ({states}, {SENT})",
                  states.count("completed") == 2 and len(SENT) == 2)

            msgs = [e["text"] for e in api("GET", "/api/chat")["events"] if e["kind"] == "user"]
            check("8 no task left open in Mission Control", not api("GET", "/api/tasks")["tasks"])
            print("stub agent was told:", msgs[-1:] if msgs else None)
            await b.close()
    finally:
        if sid:
            await call(s, "end_session", session_id=sid)
        surface.shutdown()
        viewer.terminate()
        srv.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
