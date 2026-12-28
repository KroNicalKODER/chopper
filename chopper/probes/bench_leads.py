"""Three leads from a sheet of ten (16 columns) into a contact form, the request written from the lead's notes, Clear form after
each, Submit never pressed: the form task max-productive.ai tried on Skydive (under 30 s there). Sheet and form are local
copies with invented people. Uses the agent CLI, so it costs usage.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_leads.py [--effort low]   (cwd = chopper/; CHOPPER_AGENT_MODEL picks the model)
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bench_form_entry import RUN, SAVED, ask_agent

HEAD = ["Lead ID", "Added", "Source", "Name", "Job title", "Company", "Size", "Email", "Phone", "City", "Country", "Status", "Budget",
        "Owner", "Last contact", "Notes"]
PEOPLE = [("Laura Bennett", "Lantern Foods", "Joliet"), ("Kevin Doyle", "Mill Road Printing", "Aurora"), ("Anita Rao", "Orchard Dental", "Elgin"),
          ("Marcus Hill", "Bridge Logistics", "Peoria"), ("Sofia Marin", "Blue Door Hotels", "Dubuque"), ("Peter Lang", "North Gate Tools", "Madison"),
          ("Grace Kim", "Paper Moon Books", "Decatur"), ("Omar Haddad", "Harbor Freight Lines", "Waukesha"), ("Julia Stone", "Fern Gardens", "Racine"),
          ("Victor Reyes", "Red Brick Homes", "Moline")]
NOTES = ["wants 40 lunch boxes every weekday from March; two people cannot eat nuts; asked about monthly billing",
         "old printer fails often; needs 3 colour printers on lease before June; staff training wanted",
         "opening a second clinic; needs 12 chairs and delivery on a Saturday; budget agreed",
         *("called, no answer", "asked to be called in autumn", "price too high last year", "wants a catalogue", "met at a fair",
           "asked for references", "moved office")]
FACTS = [("40", "nut"), ("3", "lease", "june"), ("12", "saturday")]  # what the request must keep of the notes
ROWS = [[f"L-{101 + i}", f"2026-12-{10 + i}", "Web", n, "Manager", c, "50-200", f"{n.split()[0].lower()}@{c.split()[0].lower()}.example",
         f"555 020 {1100 + i * 9}", t, "USA", "New", "open", "Sam", "2026-12-20", NOTES[i]] for i, (n, c, t) in enumerate(PEOPLE)]
SHEET = "<!doctype html><title>leads</title><table><tr>" + "".join(f"<th>{h}</th>" for h in HEAD) + "</tr>" + "".join(
    "<tr>" + "".join(f"<td>{v}</td>" for v in r) + "</tr>" for r in ROWS) + "</table>"
FORM = """<!doctype html><title>Contact us</title><h1>Contact us</h1><form method=post action=/submit>
<label>Name <input name=name></label><br><label>Company <input name=company></label><br><label>Email <input name=email></label><br>
<label>City <input name=city></label><br><label>Your request <textarea name=request rows=5></textarea></label><br>
<button type=button id=c>Clear form</button> <button>Submit</button></form><p id=s role=status></p><script>
c.onclick=async()=>{const f=document.forms[0],v=[...new FormData(f).values()];f.reset();s.textContent='Form cleared';
 await fetch('/cleared',{method:'POST',body:JSON.stringify(v)})}</script>"""
SUBMITTED = []


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write((SHEET if self.path == "/leads" else FORM).encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        SAVED.append(json.loads(body)) if self.path == "/cleared" else SUBMITTED.append(body)
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"
took, _, about = ask_agent(
    f"{base}/leads is a sheet of leads. Fill the contact form at {base}/ for the first three: name, company, email, city, and a "
    "request of one or two sentences written from the lead's notes, in the lead's own voice. Press Clear form after each one. Never "
    "press Submit. Nobody is there to answer, so do not ask for a page picture.")
filled = [v for v in SAVED if any(v)]
bad = sum(a != b for lead, v in zip(ROWS, filled) for a, b in zip((lead[3], lead[5], lead[7], lead[9]), v))
lost = [f for facts, v in zip(FACTS, filled) for f in facts if f not in v[4].lower().replace("three", "3").replace("forty", "40").replace("twelve", "12")]
print(f"3 leads: {took:.1f} s, {len(filled)} filled and cleared, {bad} wrong boxes, facts missing in the requests: {lost or 'none'}, "
      f"submitted {len(SUBMITTED)}, {about}")
for v in filled:
    print("  request:", v[4])
(RUN / "filled.json").write_text(json.dumps(filled, indent=1), encoding="utf-8")
sys.stdout.flush()
os._exit(0 if len(filled) == 3 and not (bad or lost or SUBMITTED) else 1)
