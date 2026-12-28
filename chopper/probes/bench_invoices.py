"""The invoices test from Lifehacker's Skydive article (macOS, December 2026): over 35 client invoices from an invoicing website in
Chrome, after a login by hand, each opened in a new tab and downloaded as a PDF, into one folder, each file labeled with the client's
name and the month; around five minutes. The website is not named, so it is a page here: 36 invented invoices, a login, and 1 s
before every answer because a real site is not on this PC. Real minimized Chrome on a scratch profile. Timed from sending the request, with the site logged in, to the
last change in the folder. Costs usage.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_invoices.py   (cwd = chopper/; CHOPPER_AGENT_MODEL picks the model)
"""
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_invoices")
FOLDER = RUN / "Invoices"
FOLDER.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_ARTIFACTS_DIR=str(RUN / "files"), CHOPPER_BROWSER_MODE="chrome", CHOPPER_BROWSER_HEADLESS="false",
                  CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "profile"), CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8863")

from bench_agent import about, show_app, turn  # noqa: E402
from pypdf import PdfReader  # noqa: E402

from chopper.agent.cli_agent import CliAgentAdapter  # noqa: E402
from chopper.core.settings import agent_settings  # noqa: E402

CLIENTS = ["Bluebird Bakery", "Cedar Dental", "Falcon Cycles", "Maple Law", "Orchid Studio", "Summit Travel"]
MONTHS = ["January", "February", "March", "April", "May", "June"]
INVOICES = {f"INV-{2041 + i * 7}": (CLIENTS[(i * 5 + i // 6) % 6], MONTHS[i // 6], f"{300 + i * 41}.00") for i in range(36)}
assert len({v[:2] for v in INVOICES.values()}) == 36
KEY, COOKIE = secrets.token_hex(8), secrets.token_hex(16)
used, fetched = [], []
CSS = "<style>body{font:16px sans-serif;max-width:800px;margin:2em auto}td,th{padding:6px 14px;text-align:left}</style>"


def pdf(number):
    client, month, amount = INVOICES[number]
    lines = [f"INVOICE {number}", f"Client: {client}", f"Period: {month} 2026", f"Total: {amount} USD"]
    text = "BT /F1 14 Tf 60 760 Td 22 TL " + " ".join(f"({x}) Tj T*" for x in lines) + " ET"
    objects = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
               "<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               f"<</Length {len(text)}>>stream\n{text}\nendstream", "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, places = "%PDF-1.4\n", []
    for i, o in enumerate(objects, 1):
        places.append(len(out))
        out += f"{i} 0 obj{o}endobj\n"
    end = len(out)
    out += "xref\n0 6\n0000000000 65535 f \n" + "".join(f"{p:010} 00000 n \n" for p in places)
    return (out + f"trailer<</Size 6/Root 1 0 R>>\nstartxref\n{end}\n%%EOF").encode()


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(1)
        path, number = self.path, self.path.rsplit("/", 1)[-1].removesuffix(".pdf")
        if path == f"/login?key={KEY}" and not used:  # stands for the login by hand; works once
            used.append(1)
            return self.answer("Logged in. <a href='/'>Invoices</a>", cookie=True)
        if COOKIE not in (self.headers.get("Cookie") or ""):
            return self.answer("Please log in in your browser.", 403)
        if path.endswith(".pdf") and number in INVOICES:
            fetched.append(number)
            return self.answer(pdf(number), kind="application/pdf")
        if number in INVOICES:
            c, m, a = INVOICES[number]
            return self.answer(f"<h1>Invoice {number}</h1><p>Client: {c}</p><p>Period: {m} 2026</p><p>Total: ${a}</p>"
                               f"<a href='/pdf/{number}.pdf'>Download PDF</a>")
        if path != "/":
            return self.answer("Not found", 404)
        self.answer("<h1>Invoices</h1><p>36 invoices</p><table><tr><th>Number<th>Client<th>Period<th>Total</tr>" + "".join(
            f"<tr><td><a target=_blank href='/invoice/{n}'>{n}</a><td>{c}<td>{m} 2026<td>${a}</tr>" for n, (c, m, a) in INVOICES.items())
            + "</table>")

    def answer(self, body, status=200, kind="text/html", cookie=False):
        data = body if isinstance(body, bytes) else f"<!doctype html><title>My invoicing</title>{CSS}{body}".encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        if kind != "text/html":
            self.send_header("Content-Disposition", f'attachment; filename="{self.path.rsplit("/", 1)[-1]}"')
        if cookie:
            self.send_header("Set-Cookie", f"session={COOKIE}; Path=/; HttpOnly; Max-Age=86400")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_port}"
last = {"names": [], "at": 0.0}


def watch():
    while True:
        names = sorted(str(p.relative_to(FOLDER)) for p in FOLDER.rglob("*") if p.is_file())
        if names != last["names"]:
            last.update(names=names, at=time.time())
        time.sleep(0.1)


threading.Thread(target=watch, daemon=True).start()
close_app = show_app()
agent = CliAgentAdapter(fast=True)
try:
    turn(agent, f"Call list_packs once, then open {BASE}/login?key={KEY} in the browser window main, then say ready.")
    start, events = turn(agent, f"Compile all my invoices from my clients from my invoicing website {BASE}/ (open in window main, I "
                         f'am logged in) in one organized folder, "{FOLDER}", with each invoice labeled with the client\'s name and '
                         "the month.", limit_s=480)
    end = time.time()
finally:
    agent.stop()
    close_app()
(RUN / "events.txt").write_text("\n".join(f"{e.kind} {e.tool or ''} {e.text or ''} {e.data}" for e in events), encoding="utf-8")
right = set()
for name in last["names"]:
    try:
        text = PdfReader(FOLDER / name).pages[0].extract_text()
    except Exception:  # not a PDF, or half a file
        continue
    for n, (c, m, _a) in INVOICES.items():
        label = Path(name).stem.lower().replace("_", " ").replace("-", " ")
        if n in text and c.lower() in label and (m.lower() in label or f"2026 {MONTHS.index(m) + 1:02}" in label
                                                 or m[:3].lower() in label.split()):
            right.add(n)
print(f"invoices: {last['at'] - start:.1f} s to the last file, {end - start:.1f} s to the agent's last word, {len(right)} of 36 right, "
      f"{len(last['names'])} files there, {len(fetched)} downloads from the site, model {agent_settings().model}, {about(events)[:900]}")
print("first names:", last["names"][:3])
sys.stdout.flush()
os._exit(0 if len(right) == len(last["names"]) == 36 else 1)
