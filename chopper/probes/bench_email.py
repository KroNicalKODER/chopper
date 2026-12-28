"""The email test of max-productive.ai's Skydive review (TextEdit, December 2026, no time given): a draft to a wholesale customer is checked
against the price guide (PDF); three planted errors (6 cases -> 4, $118 -> $108, 14 days -> 30) are corrected and two right details stay.
Draft and guide are not published: invented here around those five facts. A copy of the classic Notepad on a hidden desktop; nothing is sent.
Costs usage.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_email.py   (cwd = chopper/; CHOPPER_AGENT_MODEL picks the model)
"""
import os
import shutil
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_email")
UPLOADS = RUN / "uploads" / "email"
UPLOADS.mkdir(parents=True)
(RUN / "notepad" / "en-US").mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_PROFILE_UPLOADS_DIR=str(RUN / "uploads"), CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false",
                  CHOPPER_VIEWER_PORT="8873")
SYSTEM = Path(os.environ["SystemRoot"]) / "System32"
shutil.copy2(SYSTEM / "notepad.exe", RUN / "notepad")
shutil.copy2(SYSTEM / "en-US" / "notepad.exe.mui", RUN / "notepad" / "en-US")

from bench_agent import about, show_app, turn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from chopper.agent.cli_agent import CliAgentAdapter  # noqa: E402
from chopper.core.settings import agent_settings  # noqa: E402

DRAFT, GUIDE = RUN / "draft.txt", UPLOADS / "wholesale_price_guide.pdf"
RIGHT = ("Subject: Wholesale order of loose leaf tea\n\nHello,\n\nthank you for your interest in our wholesale tea. The minimum order is 4 cases. "
         "One case of Earl Grey costs $108 and holds 12 tins.\nShipping is free within the country. Payment is due within 30 days after delivery.\n\n"
         "Kind regards\nThe tea shop\n")
WRONG = RIGHT.replace("4 cases", "6 cases").replace("$108", "$118").replace("30 days", "14 days")
DRAFT.write_text(WRONG, encoding="utf-8", newline="\r\n")
with sync_playwright() as pw:
    page = pw.chromium.launch().new_page()
    page.set_content("<body style='font:16px sans-serif;padding:40px'><h1>Wholesale price guide 2026</h1><table cellpadding=8 border=1>"
                     "<tr><th>Tea</th><th>Tins per case</th><th>Price per case</th></tr><tr><td>Assam</td><td>12</td><td>$96</td></tr>"
                     "<tr><td>Earl Grey</td><td>12</td><td>$108</td></tr><tr><td>Darjeeling</td><td>10</td><td>$118</td></tr></table>"
                     "<p>Minimum order: 4 cases, teas can be mixed.</p><p>Shipping within the country is free.</p>"
                     "<p>Payment: within 30 days after delivery.</p>")
    page.pdf(path=str(GUIDE), format="A4")

close_app = show_app()
agent = CliAgentAdapter(fast=True)
try:
    turn(agent, "Call list_packs once, then say ready.")
    before = DRAFT.stat().st_mtime
    start, events = turn(
        agent, f"Open my draft email {DRAFT} with {RUN / 'notepad' / 'notepad.exe'} on a hidden desktop. Check it against our price guide "
        f"\"{GUIDE}\" (a file I gave you), correct only what is wrong and save it. Do not send anything.", limit_s=240)
    end = time.time()
finally:
    agent.stop()
    close_app()
(RUN / "events.txt").write_text("\n".join(f"{e.kind} {e.tool or ''} {e.text or ''} {e.data}" for e in events), encoding="utf-8")
text, saved = DRAFT.read_text(encoding="utf-8"), DRAFT.stat().st_mtime
fixed = sum(x in text for x in ("4 cases", "$108", "30 days"))
print(f"email: {saved - start:.1f} s to the saved file, {end - start:.1f} s to the agent's last word, {fixed} of 3 corrected, everything else "
      f"unchanged {text.strip() == RIGHT.strip()}, saved {saved != before}, model {agent_settings().model}, {about(events)}")
print(text)
print("it said:", (([e.text for e in events if e.kind == "done"] or [""])[-1] or "")[:500])
sys.stdout.flush()
os._exit(0 if text.strip() == RIGHT.strip() else 1)
