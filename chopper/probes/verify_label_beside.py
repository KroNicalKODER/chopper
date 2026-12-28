"""Text fields a page gave no name: known by the words in front of them, also after they moved; if that is not clear, a replay stops.
Local pages that shuffle their fields on every load and every save, headless private Chromium, MCP tool layer, no model.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_label_beside.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_label_beside")
(RUN / "logs").mkdir(parents=True)
os.environ.update(CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true",
                  CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_SCREENS_HANDOVER="false", CHOPPER_VIEWER_PORT="8851",
                  CHOPPER_VIEWER_LOCK="false", CHOPPER_GUARD_ENABLED="false")

from chopper.core.redaction import get_redactor  # noqa: E402
from chopper.db.store import SqliteChopStore  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402
from chopper.trajectory import teach  # noqa: E402

FIELDS = ["First Name", "Last Name", "City", "Phone", "Role"]
# labels the privacy filter takes for people's names; the stored step must still work in a process that never hid them
HIDDEN = {"/hidden": ["Akash Sharma", "Email", "City"], "/two": ["Akash Sharma", "Robert Williams", "City"]}
PAGE = """<!doctype html><title>people</title><form onsubmit="return false"></form><button id=go>Add person</button><script>
const names = (%s)[location.pathname] || %s, bare = location.pathname === '/bare'; let round = 0;
function draw() { const f = document.querySelector('form'); round++; f.replaceChildren();
  for (let i = 0; i < names.length; i++) { const n = names[(i * 2 + round) %% names.length], d = document.createElement('div');
    if (!bare) { const l = document.createElement('label'); l.textContent = n; d.append(l); }
    const x = document.createElement('input'); x.dataset.is = n; d.append(x); f.append(d); } }
draw(); go.onclick = async () => { const v = {}; document.querySelectorAll('input').forEach(x => v[x.dataset.is] = x.value); draw();
  await fetch('/save', {method: 'POST', body: JSON.stringify(v)}); };</script>""" % (json.dumps(HIDDEN), json.dumps(FIELDS))
SAVED, CHECKS = [], []


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def do_POST(self):
        SAVED.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


def person(i):
    return dict(zip(FIELDS, (f"Asha{i}", f"Rao{i}", f"Town{i}", f"555 01{i}", f"Clerk {i}")))


KEYS = [f.lower().replace(" ", "_") for f in FIELDS]


def params(i):
    return dict(zip(KEYS, person(i).values()))


def user(fn):
    """Real mouse and keyboard input in the teach window, as the user."""
    w = surface._WINDOWS[teach._window()]
    w.exec.submit(fn, w.page).result(timeout=30)
    time.sleep(0.4)


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    s = build_server()

    async def call(name, **args):
        return json.loads((await s.call_tool(name, args)).content[0].text)

    async def ref(word, nth=0):
        found = await call("find_elements", target={"surface": "browser"}, keywords=[word])
        return [m for m in found["data"]["results"][0]["matches"] if "type" in m["actions"] or "button" in m["path"]][nth]["ref"]

    try:
        await call("record_start", slug="person", title="add a person", params=params(0))
        await call("browser_navigate", url=base + "/form")
        typed = [(await call("browser_type", ref=await ref(f), text=v))["ok"] for f, v in person(0).items()]
        await call("browser_click", ref=await ref("Add person"))
        await call("record_stop")
        check("1 nameless boxes are found by the words in front of them", all(typed) and SAVED == [person(0)])
        SAVED.clear()
        done = [(await call("replay", slug="person", params=params(i), window="main"))["ok"] for i in range(1, 7)]
        check(f"2 six replays in one window, the boxes elsewhere each time: every value in its box ({len(SAVED)} saved)",
              all(done) and SAVED == [person(i) for i in range(1, 7)])

        await call("record_start", slug="bare", title="no words at all")
        await call("browser_navigate", url=base + "/bare")
        await call("browser_type", ref=await ref("textbox", 2), text="third box")
        await call("record_stop")
        out = await call("replay", slug="bare")
        check("3 boxes without any words: the replay stops instead of taking the first one",
              not out["ok"] and "not guessing" in json.dumps(out))
        await call("browser_close")

        SAVED.clear()
        teach.start(base + "/form")

        def type_into(field, text):
            user(lambda p: (p.click(f"input[data-is='{field}']"), p.keyboard.type(text)))
        for f, v in person(0).items():
            type_into(f, v)
        user(lambda p: p.click("#go"))
        view = teach.stop()
        labels = [x["label"] for x in view["steps"]]
        steps = {str(i): k for i, x in enumerate(view["steps"]) for k, f in zip(KEYS, FIELDS) if x["label"] == f'textbox "{f}"'}
        saved = teach.save(SqliteChopStore(), "taught", "Taught: add a person", steps)
        SAVED.clear()
        out = await call("replay", slug="taught", params=params(7)) if saved["ok"] else saved
        check(f"4 taught by hand and replayed with another person {labels}", out["ok"] and SAVED == [person(7)])
        await call("browser_close")

        def forget():  # what a restart of the server loses
            pmap = get_redactor().pmap
            pmap.by_value.clear(), pmap.by_ph.clear(), pmap.counters.clear()
        outs = []
        for path in HIDDEN:
            forget()
            await call("record_start", slug=path[1:], title="hidden names")
            await call("browser_navigate", url=base + path)
            found = (await call("find_elements", target={"surface": "browser"}, keywords=["textbox"]))["data"]["results"][0]["matches"]
            await call("browser_type", ref=[m["ref"] for m in found if "{{PERSON" in m["path"]][-1], text="typed here")
            await call("browser_click", ref=await ref("Add person"))
            await call("record_stop")
            await call("browser_close")
            used = next(k for k, v in SAVED[-1].items() if v)
            SAVED.clear()
            forget()
            if path == "/two":  # as recorded before names had a mark
                outs.append((await call("replay", slug="two"), [k for x in SAVED for k, v in x.items() if v]))
                await call("browser_close")
                SAVED.clear()
                with sqlite3.connect(RUN / "chopper.db") as db:
                    for i, text in db.execute("select rowid, inputs from step where inputs like '%\"mark\"%'").fetchall():
                        el = json.loads(text)
                        el["ref"]["$element"].pop("mark")
                        db.execute("update step set inputs = ? where rowid = ?", (json.dumps(el), i))
            outs.append((await call("replay", slug=path[1:]), [k for x in SAVED for k, v in x.items() if v]))
        check(f"5 a box whose words are hidden from the AI is found again after a restart {outs[0][1]}", outs[0][0]["ok"] and outs[0][1] == ["Akash Sharma"])
        check(f"6 with two such boxes the right one is taken {outs[1][1]}", outs[1][0]["ok"] and len(outs[1][1]) == 1 and outs[1][1] == [used])
        check("7 two such boxes in an older recording: the replay stops instead of guessing", not outs[2][0]["ok"] and not outs[2][1] and "not guessing" in json.dumps(outs[2][0]))
        raw = (RUN / "chopper.db").read_bytes() + (RUN / "chopper.db-wal").read_bytes() if (RUN / "chopper.db-wal").exists() else (RUN / "chopper.db").read_bytes()
        check("8 the hidden names are not in the stored steps", b"Robert Williams" not in raw and b'\\"Akash' not in raw)
    finally:
        await asyncio.to_thread(surface.shutdown)
    print(f"{sum(CHECKS)}/{len(CHECKS)}  {RUN}", flush=True)
    os._exit(0 if len(CHECKS) == 8 and all(CHECKS) else 1)


asyncio.run(main())
