"""A box that keeps only its own suggestions (a job site's "Current location"): the suggestions show, can be clicked and replayed; if
the page empties a box again, the agent is told and a replay does not report success. Refs from the page outline are recorded too.
Local page, headless private Chromium, MCP tool layer, no model.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_suggestions.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_suggestions")
(RUN / "logs").mkdir(parents=True)
os.environ.update(CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true",
                  CHOPPER_BROWSER_PERSISTENT="false", CHOPPER_BROWSER_MODE="chromium", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_SCREENS_HANDOVER="false", CHOPPER_VIEWER_PORT="8852",
                  CHOPPER_VIEWER_LOCK="false", CHOPPER_GUARD_ENABLED="false")

from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

# behaves like the real one: looks for places half a second after a key press, forgets the text when left without a choice
PAGE = b"""<!doctype html><title>apply</title><div><div>Current location</div><input id=place><div id=list style="cursor:pointer"></div></div>
<label>Company <input id=company></label><button id=go>Done</button><script>
let timer, chosen = ''; const all = {Lis: ['Lisbon, PRT', 'Lisbon, WI, USA'], Osl: ['Oslo, NOR', 'Oslo, MN, USA']};
place.oninput = () => { chosen = ''; };
place.onkeydown = () => { clearTimeout(timer); timer = setTimeout(() => { list.replaceChildren(...(all[place.value.slice(0, 3)] || []).map(t => {
  const d = document.createElement('div'); d.textContent = t; d.onmousedown = () => { place.value = chosen = t; list.replaceChildren(); }; return d; })); }, 500); };
place.onblur = () => { if (!chosen) { place.value = ''; list.replaceChildren(); } };
go.onclick = () => fetch('/save', {method: 'POST', body: JSON.stringify([place.value, company.value])});</script>"""
SAVED, CHECKS = [], []


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def do_POST(self):
        SAVED.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base, s = f"http://127.0.0.1:{srv.server_port}/", build_server()

    async def call(name, **args):
        return json.loads((await s.call_tool(name, args)).content[0].text)

    async def outline(role, name=""):  # the ref as the agent may take it: from the page outline, not from a search
        lines = (await call("get_ui_tree", target={"surface": "browser"}, debug=True, depth=6))["data"]["outline"]
        return next(line.split()[0] for line in lines if f' {role} "{name}' in line)

    async def ref(word, role):
        found = await call("find_elements", target={"surface": "browser"}, keywords=[word])
        return next(m["ref"] for m in found["data"]["results"][0]["matches"] if m["path"].rsplit(" > ", 1)[-1].startswith(role))

    async def job(slug, pick):
        await call("record_start", slug=slug, title=slug, params={"typed": "Lis", "place": "Lisbon, WI, USA"} if pick else {})
        await call("browser_navigate", url=base)
        await call("browser_type", ref=await outline("textbox", "Current location"), text="Lis")
        if pick:
            await asyncio.sleep(1)
            out = await call("browser_click", ref=await ref("Lisbon, WI, USA", "generic"))
            print("click", json.dumps(out)[:300])
        told = await call("browser_type", ref=await outline("textbox", "Company"), text="Tea Shop")
        await call("browser_click", ref=await ref("Done", "button"))
        rec = await call("record_stop")
        await call("browser_close")
        return told, rec

    try:
        told, rec = await job("left", False)
        check(f"1 the page empties the box: the agent is told {told['data'].get('emptied')}",
              SAVED == [["", "Tea Shop"]] and "Current location" in told["data"]["emptied"]["field"])
        out = await call("replay", slug="left")
        check("2 a replay in which the box ends up empty does not report success", not out["ok"] and "emptied" in json.dumps(out))
        await call("browser_close")
        SAVED.clear()
        told, rec = await job("picked", True)
        check(f"3 the suggestions show, one is clicked and stays {SAVED}", SAVED == [["Lisbon, WI, USA", "Tea Shop"]] and "emptied" not in told["data"])
        SAVED.clear()
        outs = [await call("replay", slug="picked", params=p) for p in ({"typed": "Osl", "place": "Oslo, NOR"}, {"typed": "Lis", "place": "Lisbon, PRT"},
                                                                       {"typed": "Osl", "place": "Oslo, MN, USA"})]
        check(f"4 refs from the outline are recorded; three replays with other places {SAVED}",
              rec["ok"] and all(o["ok"] for o in outs) and [x[0] for x in SAVED] == ["Oslo, NOR", "Lisbon, PRT", "Oslo, MN, USA"])
        if not all(o["ok"] for o in outs):
            print(json.dumps(outs)[:1500])

        from chopper.trajectory.record import RECORDER
        await call("record_start", slug="lost", title="lost")
        RECORDER.observe("browser_click", {"ref": "e999", "window": "main"}, {"ok": True, "data": {}})
        out = await call("record_stop")
        check("5 a step nobody could find again is refused, not saved", not out["ok"] and "could not find again" in out["error"]["message"])
        await call("record_cancel")
    finally:
        await asyncio.to_thread(surface.shutdown)
    print(f"{sum(CHECKS)}/{len(CHECKS)}  {RUN}", flush=True)
    os._exit(0 if len(CHECKS) == 5 and all(CHECKS) else 1)


asyncio.run(main())
