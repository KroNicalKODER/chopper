"""How long Chopper takes for the form test in Skill Leap AI's Skydive video (youtube.com/watch?v=UAQsyKIem7w, 9:08: 20 new
customers of 8 boxes from a sheet into a form, 160 boxes, 0 mistakes, 1:39 on the form's own clock). The form is rebuilt from
the picture with invented customers; the sheet is a page here. Repeats run without AI in a real minimized Chrome on a scratch
profile. These cost usage: --ai, the agent CLI does the whole job itself; --csv, the form is recorded already and the agent gets the
list as a CSV file. --effort low: it thinks less.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_form_entry.py [--ai | --csv] [--effort low]   (cwd = chopper/)
"""
import asyncio
import csv
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_form_entry")
(RUN / "logs").mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_MODE="chrome",
                  CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "profile"), CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8847", CHOPPER_PROFILE_UPLOADS_DIR=str(RUN / "uploads"))

from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

FIELDS = ["Cafe name", "Contact", "Email", "Phone", "City", "Coffee", "Bags per month", "Delivery day"]
KEYS = ["cafe", "contact", "email", "phone", "city", "coffee", "bags", "day"]
COFFEE, DAYS = ["House Blend", "Winter Blend", "Decaf", "Espresso Blend", "Ethiopia", "Colombia"], ["Mon", "Tue", "Wed", "Thu", "Fri"]
CAFES = ("Lantern Cafe|Mill Road Coffee|The Early Cup|Bridge Street Cafe|Blue Door Coffee|Orchard Cafe|North Gate Coffee|Paper Moon Cafe|"
         "Station Coffee|Harbor Cup|Little Fern Cafe|Corner Table|Red Brick Coffee|Sunny Side Cafe|Old Town Beans|Quiet Hour Cafe|"
         "Garden Gate Coffee|Fox and Kettle|River Bend Cafe|Maple Street Coffee").split("|")
PEOPLE = ("Laura Bennett|Kevin Doyle|Anita Rao|Marcus Hill|Sofia Marin|Peter Lang|Grace Kim|Omar Haddad|Julia Stone|Victor Reyes|"
          "Hannah Cole|Daniel Fox|Ruth Meyer|Neil Carter|Priya Nair|Tom Walsh|Elena Petrova|Sam Porter|Nina Berg|Carl Jensen").split("|")
CITIES = "Joliet|Aurora|Elgin|Peoria|Dubuque|Madison|Decatur|Waukesha|Racine|Moline".split("|")
SAVED = []


def row(i):
    first, last = PEOPLE[i].lower().split()
    return dict(zip(KEYS, (CAFES[i], PEOPLE[i], f"{first}.{last}@example.com", f"555 010 {1200 + i * 7}", CITIES[i % 10], COFFEE[i % 6],
                           str(5 + i), DAYS[(i * 3) % 5])))


ROWS = [row(i) for i in range(20)]
HTML = """<!doctype html><title>Copper Kettle: new customer form</title><style>body{font:16px sans-serif;max-width:640px;margin:0 auto}
form{display:grid;grid-template-columns:1fr 1fr;gap:12px}input,select{display:block;width:95%;height:34px}.w{grid-column:1/3}
[aria-pressed=true]{background:#432;color:#fff}</style><h1>New customer form</h1><p><b id=t>0:00</b> Time <b id=n>0</b> Customers saved</p><form>"""
HTML += "".join(f"<label>{f}<input></label>" for f in FIELDS[:5])
HTML += "<label>Coffee<select><option value=''>Choose one</option>" + "".join(f"<option>{c}</option>" for c in COFFEE) + "</select></label>"
HTML += "<label>Bags per month<input></label><div class=w role=group aria-label='Delivery day'>Delivery day<br>"
HTML += "".join(f"<button type=button class=d aria-pressed=false>{d}</button> " for d in DAYS)
HTML += """</div><button type=button class=w id=save>Save customer</button></form><p id=e role=alert></p><script>
const boxes=[...document.querySelectorAll('input,select')],days=[...document.querySelectorAll('.d')];let t0=0,count=0;
const pick=b=>days.forEach(d=>d.setAttribute('aria-pressed',d===b));
document.addEventListener('input',()=>t0||=Date.now());days.forEach(d=>d.onclick=()=>pick(d));
setInterval(()=>{if(t0){const s=Math.round((Date.now()-t0)/1000);t.textContent=(s/60|0)+':'+String(s%60).padStart(2,'0')}},500);
save.onclick=async()=>{const day=days.find(d=>d.getAttribute('aria-pressed')==='true'),v=boxes.map(b=>b.value);
 if(!day||v.some(x=>!x)){e.textContent='Fill in every box';return}
 e.textContent='';boxes.forEach(b=>b.value='');pick(null);n.textContent=++count;
 await fetch('/save',{method:'POST',body:JSON.stringify([...v,day.textContent])})};</script>"""
LIST = "<!doctype html><title>new customers</title><table><tr>" + "".join(f"<th>{h}</th>" for h in FIELDS) + "</tr>" + "".join(
    "<tr>" + "".join(f"<td>{v}</td>" for v in r.values()) + "</tr>" for r in ROWS) + "</table>"


class Form(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write((LIST if self.path == "/list" else HTML).encode())

    def do_POST(self):
        SAVED.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


def wrong(want):
    """Boxes that differ from the sheet; a form not saved counts as 8."""
    got = {tuple(r) for r in SAVED}
    return sum(min((sum(a != b for a, b in zip(w, g)) for g in got), default=8) for w in want) + 8 * abs(len(SAVED) - len(want))


def ask_agent(ask):
    """The agent CLI alone, the way the Chopper app starts it: (seconds, its result, one line about it)."""
    from chopper.agent.cli_agent import find_cli, mcp_config_file
    from chopper.core.settings import AgentSettings
    cfg = AgentSettings()
    effort = sys.argv[sys.argv.index("--effort") + 1] if "--effort" in sys.argv else ""
    SAVED.clear()
    t0 = time.perf_counter()
    out = subprocess.run([find_cli(), "-p", ask, "--output-format", "json", "--mcp-config", str(mcp_config_file()),
                          "--strict-mcp-config", "--tools", "", "--allowedTools", cfg.allowed_tools, "--model", cfg.model,
                          *(["--effort", effort] if effort else [])],
                         cwd=RUN, capture_output=True, text=True, encoding="utf-8", timeout=420, stdin=subprocess.DEVNULL)
    took = time.perf_counter() - t0
    (RUN / "ai.json").write_text(out.stdout or out.stderr, encoding="utf-8")
    r = json.loads(out.stdout)
    return took, r, (f"AI turns {r.get('num_turns')}, ${r.get('total_cost_usd', 0):.2f} at API prices, model {cfg.model}, effort "
                     f"{effort or 'default'}\n  it said: {str(r.get('result'))[:300]}")


def with_ai(what, ask):
    took, _, about = ask_agent(ask + " Say how many you saved. Nobody is there to answer, so do not ask for a page picture.")
    want = sorted(list(r.values()) for r in ROWS)
    print(f"20 forms, {what}: {took:.1f} s, {len(SAVED)} saved, {wrong(want)} wrong boxes, {about}", flush=True)
    return not wrong(want)


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Form)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if "--ai" in sys.argv:
        base = f"http://127.0.0.1:{srv.server_port}"
        return await asyncio.to_thread(
            with_ai, "first time with AI", f"The page {base}/list is a sheet with 20 new customers. Enter every one of them into the "
            f"form at {base}/ and press Save customer after each. Work out one customer while recording it as a Chop with the eight "
            "values as params, then use that Chop for the others.")
    s = build_server()

    async def call(name, **args):
        out = json.loads((await s.call_tool(name, args)).content[0].text)
        if not out["ok"]:
            raise SystemExit(f"{name}: {out['error']}")
        return out["data"]

    async def ref(word):
        return (await call("find_elements", target={"surface": "browser"}, keywords=[word]))["results"][0]["matches"][0]["ref"]

    async def timed(what, rows, run):
        SAVED.clear()
        t0 = time.perf_counter()
        await run(rows)
        took, bad = time.perf_counter() - t0, wrong(sorted(list(r.values()) for r in rows))
        print(f"{what}: {took:.1f} s, {len(SAVED)} of {len(rows)} saved, {bad} wrong boxes", flush=True)
        return not bad
    good = []
    try:
        await call("record_start", slug="customer", title="one customer", params=ROWS[0])
        await call("browser_navigate", url=f"http://127.0.0.1:{srv.server_port}/")
        for key, field in zip(KEYS[:7], FIELDS):
            if key == "coffee":
                await call("browser_select_option", ref=await ref(field), value=ROWS[0][key])
            else:
                await call("browser_type", ref=await ref(field), text=ROWS[0][key])
        await call("browser_click", ref=await ref(ROWS[0]["day"]))
        await call("browser_click", ref=await ref("Save customer"))
        await call("record_stop")
        await call("browser_close")
        if "--csv" in sys.argv:  # the form is known; the AI gets the list as a file whose columns are named differently
            (RUN / "uploads").mkdir()
            with open(RUN / "uploads" / "customers.csv", "w", newline="", encoding="cp1252") as f:
                csv.writer(f).writerows([["Shop", "Person", "Mail", "Tel", "Town", "Roast", "Monthly bags", "Drop-off"],
                                         *(r.values() for r in ROWS)])
            await asyncio.to_thread(surface.shutdown)
            return await asyncio.to_thread(with_ai, "known form, list as CSV", "I gave you the file customers.csv. Use my Chop "
                                           "\"one customer\" for every row in it.")

        async def one_by_one(rows):
            for r in rows:
                await call("replay", slug="customer", params=r, window="form")

        async def together(rows):
            await call("replay_many", runs=[{"slug": "customer", "params": r} for r in rows])
        good.append(await timed("20 forms, one after another in one window", ROWS, one_by_one))
        good.append(await timed("20 forms, 4 at a time", ROWS, together))
    finally:
        surface.shutdown()
        srv.shutdown()
    return all(good)


if __name__ == "__main__":
    ok = asyncio.run(main())
    sys.stdout.flush()
    os._exit(0 if ok else 1)
