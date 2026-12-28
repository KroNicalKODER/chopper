"""The order task from alekseialeinikov.com's Skydive test (macOS, 2026-12-22, about 11 s, 6 of 6): order.txt, copied from the
screenshot, is filled in from its own Request line in a text editor and saved. Here the editor is a copy of the classic Notepad
on a hidden desktop (the new one would open the user's own tabs). Timed like there: from sending the request, with the chat
already open, to the last change of the file. Costs usage.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_order.py   (cwd = chopper/; CHOPPER_AGENT_MODEL picks the model)
"""
import os
import shutil
import sys
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_order")
(RUN / "notepad" / "en-US").mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8855")
SYSTEM = Path(os.environ["SystemRoot"]) / "System32"
shutil.copy2(SYSTEM / "notepad.exe", RUN / "notepad")
shutil.copy2(SYSTEM / "en-US" / "notepad.exe.mui", RUN / "notepad" / "en-US")
ORDER = RUN / "order.txt"
BLANK = ("NEW ORDER (fictional)\n\nRequest: Mia Example from Example GmbH needs 14 black desk lamps, delivered on 15 January 2027.\n\n"
         "Customer: \nCompany: \nProduct: \nColor: \nQuantity: \nDelivery date: \n")
WANT = ["Customer: Mia Example", "Company: Example GmbH", "Product: desk lamp", "Color: black", "Quantity: 14",
        "Delivery date: 15 January 2027"]
ORDER.write_text(BLANK, encoding="utf-8", newline="\r\n")

from bench_agent import about, show_app, turn  # noqa: E402

from chopper.agent.cli_agent import CliAgentAdapter  # noqa: E402
from chopper.core.settings import agent_settings  # noqa: E402

close_app = show_app()
agent = CliAgentAdapter(fast=True)


try:
    turn(agent, "Call list_packs once, then say ready.")
    before = ORDER.stat().st_mtime
    start, events = turn(agent, f"Open {ORDER} with {RUN / 'notepad' / 'notepad.exe'} on a hidden desktop, fill in the six fields from the "
                         "request, then save it.")
    total = time.time() - start
finally:
    agent.stop()
    close_app()
text = ORDER.read_text(encoding="utf-8")
right = sum(w.casefold() in text.casefold() for w in WANT)
kept = text.splitlines()[:3] == BLANK.splitlines()[:3]
saved = ORDER.stat().st_mtime
print(f"order: {saved - start:.1f} s to the saved file ({total:.1f} s to the agent's last word), {right} of 6 fields right, rest unchanged "
      f"{kept}, model {agent_settings().model}, "
      f"{about(events)}")
(RUN / "events.txt").write_text("\n".join(f"{e.kind} {e.tool or ''} {e.text or ''} {e.data}" for e in events), encoding="utf-8")
sys.stdout.flush()
os._exit(0 if right == 6 and kept and saved != before else 1)
