"""The Chopper app is told of every change at once, and its slow look still finds what nobody told (no model, stub agent).

"on": six kinds of changes, each has to reach the page long before the 30 s look. "off": the same with every signal cut and a
look every 4 s; all of them have to arrive all the same and be noted in logs/missed_signals.log.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_signals.py [on|off]   (cwd = chopper/; without a word: both, side by side)
"""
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

if len(sys.argv) < 2:
    sys.exit(max(p.wait() for p in [subprocess.Popen([sys.executable, __file__, m]) for m in ("on", "off")]))
MODE = sys.argv[1]
OFF, LOOK = MODE == "off", 4
RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime(f"%Y%m%d_%H%M%S_verify_signals_{MODE}")
(RUN / "web").mkdir(parents=True)
PORT = 8871 if OFF else 8870
os.environ.update(CHOPPER_VIEWER_LOCK="false", CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_DB=str(RUN / "chopper.db"),
                  CHOPPER_VAULT_DB=str(RUN / "vault.db"), CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_AGENT_ADAPTER="stub", CHOPPER_AGENT_STUB_DELAY_S="3", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_HEADLESS="true", CHOPPER_SCREENS_HANDOVER="false")
if OFF:
    os.environ.update(CHOPPER_VIEWER_PUSH_LOOK_S=str(LOOK), CHOPPER_TASKS_RECHECK_S=str(LOOK))
from chopper.agent import NEWS  # noqa: E402
from chopper.core import usertasks, workers  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402
from chopper.surfaces.desktop import AVAILABLE as DESKTOP  # noqa: E402
from chopper.trajectory import teach  # noqa: E402
from chopper.viewer import server as app  # noqa: E402

CHECKS, NEWEST = [], {}
CAME = threading.Condition()
LIMIT = LOOK * 2 + 1.5 if OFF else 1.0


def check(name, cond, note=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'} {MODE}: {name} ({note})", flush=True)


def listen():
    con = http.client.HTTPConnection("127.0.0.1", PORT)
    con.request("GET", "/api/events?page=probe", headers={"Host": f"127.0.0.1:{PORT}"})
    r, topic = con.getresponse(), ""
    while line := r.readline().decode():
        if line.startswith("event: "):
            topic = line[7:].strip()
        elif line.startswith("data: "):
            with CAME:
                NEWEST.setdefault(topic, []).append(json.loads(line[6:]))
                CAME.notify_all()


def told(name, topic, seen, change, extra=0.0):
    """change() happens; how long until a message of the topic shows it?"""
    with CAME:
        n = len(NEWEST.get(topic, []))
    change()
    at = time.monotonic()
    with CAME:
        there = CAME.wait_for(lambda: any(seen(m) for m in NEWEST.get(topic, [])[n:]), timeout=LIMIT + extra + 5)
    took = time.monotonic() - at
    check(name, there and took <= LIMIT + extra, f"{took:.2f} s")


def post(path, body):
    con = http.client.HTTPConnection("127.0.0.1", PORT)
    con.request("POST", path, json.dumps(body), {"X-Chopper": "1", "Content-Type": "application/json", "Host": f"127.0.0.1:{PORT}"})
    return json.loads(con.getresponse().read())


def python(code):
    return subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def hidden_desktop():
    from chopper.surfaces.desktop.winapi import desktops

    name, handle = f"Chopper_probe_{MODE}", []
    told("2 a hidden desktop is made", "screens", lambda m: any(d["desktop"] == name for d in m["desktops"]),
         lambda: handle.append(desktops.create_desktop(name)))
    time.sleep(2)

    def end():
        desktops.close_desktop(handle[0])
        app._feeds[name].stop()
        app._closed.add(name)
    told("3 and is gone again", "screens", lambda m: not any(d["desktop"] == name and not d["ended"] for d in m["desktops"]), end)


def main():
    if OFF:
        app.HUB.poke = lambda *topics: None
        app._file_changed = app._data_changed = lambda name: None
        NEWS.call = teach.CHANGED.call = None
    threading.Thread(target=app.main, daemon=True).start()
    time.sleep(3)
    app._get_agent("c1") if OFF else None
    threading.Thread(target=listen, daemon=True).start()
    time.sleep(3)

    other = python("from chopper.db.store import SqliteChopStore as S\ns=S()\nprint('ready',flush=True)\ninput()\ns.add_version(s.create_chop('made-elsewhere','Made elsewhere'),[],'human')\ninput()")
    other.stdout.readline()
    told("1 another program saves a Chop", "chops", lambda m: any(c["slug"] == "made-elsewhere" for c in m["chops"]),
         lambda: (other.stdin.write("\n"), other.stdin.flush()))
    other.kill()

    if DESKTOP:
        hidden_desktop()

    asker = python("from chopper.core import usertasks as u\nimport os\nt=u.create('approve',f'agent:{os.getpid()}','of a program that dies',{})\nprint(t.id,flush=True)\ninput()")
    tid = asker.stdout.readline().strip()
    with CAME:
        CAME.wait_for(lambda: any(t["id"] == tid for t in NEWEST["tasks"][-1]["tasks"]), timeout=LIMIT + 5)
    told("4 the program that asked something ends", "tasks", lambda m: not any(t["id"] == tid for t in m["tasks"]), asker.kill)

    told("5 a background agent starts, and its first words show", "agents", lambda m: any(w["events"] for w in m["workers"]),
         lambda: workers.save(workers.Worker(id="w1", title="t", task="hello", requested_by=os.getpid())))
    told("6 it ends 3 s later", "agents", lambda m: any(w["state"] == "done" for w in m["workers"]), lambda: None, extra=3)

    post("/api/chat", {"message": "work", "chat": "c1"})
    t = usertasks.create("question", f"agent:{os.getpid()}", "colour?", {})
    usertasks.update(t.id, state="done")
    told("7 a busy agent is told of a finished task when its turn ends", "chat",
         lambda m: any(e["kind"] == "user" and "colour?" in e["text"] for e in m["events"]), lambda: None, extra=3.5)

    (RUN / "web" / "a.html").write_text("<button>Press me</button>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(RUN / "web"))
    handler.func.log_message = lambda *a: None
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    assert teach.start(f"http://127.0.0.1:{web.server_port}/a.html")["ok"]
    window = surface.browser_settings().teach_window
    told("8 a step the user shows in Teach", "teach", lambda m: any(s["tool"] == "browser_click" for s in m["steps"]),
         lambda: surface._run(window, lambda w: (w.page.click("button"), {"ok": True})[1]), extra=1)
    teach.stop()
    missed = RUN / "logs" / "missed_signals.log"
    lines = missed.read_text().split("\n") if missed.exists() else []
    topics = sorted({x.split(" ")[-1] for x in lines if x})
    check("9 the log names what the look had to find", set(topics) >= {"chops", "tasks", "agents", "chat", "teach"} if OFF
          else not set(topics) - {"screens"}, topics)  # another open Chopper app can hold a closed desktop a little longer
    surface.shutdown()
    print(f"\n{MODE}: {sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}", flush=True)
    os._exit(0 if all(CHECKS) else 1)


if __name__ == "__main__":
    main()
