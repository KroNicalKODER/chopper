"""Known terms: text the model already has is not masked back to it. MCP tool layer, scratch DB, local page.

Agent tool arguments are learned (placeholders are not); the hosted agent's MCP server also reads the user's chat lines
from a file the viewer writes. Vault values and secrets stay masked. A Chop recorded with an agent-typed name keeps it
plain and replays in a fresh process. Needs internet for one wikipedia call; starts the agent CLI without a message.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_known_terms.py   (cwd = chopper/)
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

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_known_terms")
RUN.mkdir(parents=True)
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_AGENT_KNOWN_TERMS_FILE"] = str(RUN / "known_terms.txt")
os.environ["CHOPPER_LOGS_DIR"] = str(RUN / "logs")  # never the user's own chats
os.environ["CHOPPER_VIEWER_PORT"] = PORT = "8797"

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.core.redaction import RedactionConfig, Redactor, Vault  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402

PAGE = ('<title>Known terms</title><p id="story">Akash Sharma met Robert Williams near Mount Everest in Nepal.</p>'
        '<label>Visitor <input id="v" aria-label="Visitor"></label>')
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:300])
    return out


async def ref(s, keyword):
    found = await call(s, "find_elements", target={"surface": "browser"}, keywords=[keyword])
    return found["data"]["results"][0]["matches"][0]["ref"]


async def story(s):
    return (await call(s, "browser_read_text", ref=await ref(s, "paragraph")))["data"]["text"]


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/"
    s = build_server()
    try:
        await call(s, "browser_navigate", url=url)
        before = await story(s)
        check(f"before: every name masked ({before})",
              not any(n in before for n in ("Akash", "Robert", "Everest")))
        robert_ph = next(w for w in before.split("met ")[1:]).split(" near")[0]

        await call(s, "record_start", slug="visitor", title="type a visitor name")
        await call(s, "browser_navigate", url=url)
        await call(s, "browser_type", ref=await ref(s, "Visitor"), text="Akash Sharma")
        rec = await call(s, "record_stop")
        after = await story(s)
        check(f"agent typed 'Akash Sharma': now plain, the others still masked ({after})",
              "Akash Sharma" in after and "Robert" not in after and "Everest" not in after)
        await call(s, "browser_type", ref=await ref(s, "Visitor"), text=robert_ph)
        again = await story(s)
        check(f"a placeholder the agent passed is not learned ({robert_ph} stays masked)", "Robert" not in again)

        wiki = await call(s, "wikipedia", query="Mount Everest")
        check(f"wikipedia('Mount Everest'): the title is plain ({wiki['data'].get('title')})",
              wiki["ok"] and wiki["data"]["title"] == "Mount Everest")

        import sqlite3
        with sqlite3.connect(RUN / "chopper.db") as db:
            stored = [r[0] for r in db.execute("SELECT inputs FROM step WHERE action = 'browser_type'")]
        check(f"recorded step keeps the agent-typed name plain ({rec['data']['steps']} steps)",
              any("Akash Sharma" in x for x in stored) and not any("{{" in x for x in stored))
    finally:
        await call(s, "browser_close")
    fresh = subprocess.run([sys.executable, "-c", (
        "import asyncio, json; from chopper.mcp.server import build_server\n"
        "async def m():\n s = build_server()\n"
        " r = json.loads((await s.call_tool('replay', {'slug': 'visitor'})).content[0].text)\n"
        " print('RESULT', r['ok'], r['data'] and r['data']['state'])\n"
        "asyncio.run(m())")], capture_output=True, text=True, env=os.environ.copy(), timeout=300)
    line = next((x for x in fresh.stdout.splitlines() if x.startswith("RESULT")), fresh.stderr[-300:])
    check(f"replayed in a fresh process (no placeholder refusal): {line}", line == "RESULT True completed")

    # chat file (B), vault, in-process redactors
    path = RUN / "chat_terms.txt"
    path.write_text("please look up Priyanshu Verma\n", encoding="utf-8")
    red = Redactor(RedactionConfig(known_terms_file=str(path)), vault=Vault({}))
    check("chat line 'Priyanshu Verma' is not masked", "Priyanshu Verma" in red.redact("Priyanshu Verma wrote a book."))
    time.sleep(0.05)
    with path.open("a", encoding="utf-8") as f:
        f.write("and Harsh Gupta\n")
    os.utime(path, (time.time() + 5, time.time() + 5))
    check("a line added later is picked up", "Harsh Gupta" in red.redact("Harsh Gupta wrote another one."))
    check("other names in the same text still masked", "John Miller" not in red.redact("John Miller and Priyanshu Verma met."))
    vred = Redactor(RedactionConfig(), vault=Vault({"my_name": ("Tanmay Kulkarni", "PERSON")}))
    vred.learn("search for Tanmay Kulkarni")
    check("a vault value stays masked even after the agent passed it",
          "Tanmay" not in vred.redact("Profile of Tanmay Kulkarni."))
    off = Redactor(RedactionConfig(known_terms=False), vault=Vault({}))
    off.learn("Akash Sharma")
    check("CHOPPER_REDACT_KNOWN_TERMS=false keeps masking", "Akash" not in off.redact("Akash Sharma called."))

    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env={**os.environ, "CHOPPER_AGENT_ADAPTER": "stub"},
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    try:
        for _ in range(60):
            try:
                c = http.client.HTTPConnection("127.0.0.1", int(PORT), timeout=5)
                c.request("POST", "/api/chat", body=json.dumps({"message": "please find Yash Mehta"}),
                          headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
                c.getresponse().read()
                break
            except OSError:
                time.sleep(0.25)
        terms = Path(os.environ["CHOPPER_AGENT_KNOWN_TERMS_FILE"])
        check("viewer wrote the chat line to the known-terms file",
              terms.exists() and "please find Yash Mehta" in terms.read_text(encoding="utf-8"))
    finally:
        viewer.terminate()

    from chopper.agent.cli_agent import CliAgentAdapter
    agent = CliAgentAdapter()
    proc = agent._start()  # no message: no model call
    try:
        env_seen = None
        for _ in range(40):
            time.sleep(0.5)
            for p in psutil.Process(proc.pid).children(recursive=True):
                try:
                    if "chopper.mcp.server" in " ".join(p.cmdline()):
                        env_seen = p.environ().get("CHOPPER_REDACT_KNOWN_TERMS_FILE")
                except psutil.Error:
                    pass
            if env_seen:
                break
        check(f"hosted agent's MCP server reads the chat file ({env_seen})",
              env_seen == os.environ["CHOPPER_AGENT_KNOWN_TERMS_FILE"])
    finally:
        agent._proc = proc
        agent.stop()
        srv.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
