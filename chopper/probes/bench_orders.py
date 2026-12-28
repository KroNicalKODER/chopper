"""The sales sheet test of max-productive.ai's Skydive review (Apple Numbers, December 2026, about 30 s from the untouched sheet to the
finished chart): 500 fictional tea shop orders over ten months, find the month with the highest revenue and make a bar chart of revenue by
month. Theirs is not published: this sheet is invented, with their answer (October 2026, $1,736). Excel on a hidden desktop here, and the
workbook is saved so that the chart can be checked, which theirs did not include. Costs usage.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_orders.py   (cwd = chopper/; CHOPPER_AGENT_MODEL picks the model)
"""
import csv
import os
import random
import re
import sys
import threading
import time
import zipfile
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_orders")
(RUN / "uploads" / "orders").mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_ARTIFACTS_DIR=str(RUN / "files"), CHOPPER_PROFILE_UPLOADS_DIR=str(RUN / "uploads"),
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8871")

import psutil  # noqa: E402
from bench_agent import about, show_app, turn  # noqa: E402

from chopper.agent.cli_agent import CliAgentAdapter  # noqa: E402
from chopper.core.settings import agent_settings  # noqa: E402

SHEET, BOOK = RUN / "uploads" / "orders" / "tea_orders.csv", RUN / "tea_orders.xlsx"
TEAS = {"Assam": 9, "Darjeeling": 14, "Earl Grey": 8, "Jasmine": 11, "Matcha": 22, "Oolong": 16, "Peppermint": 6, "Rooibos": 7}
rnd = random.Random(7)


def month(number, orders, total=None):
    """That many orders, together `total` or clearly less than October."""
    while True:
        rows = [[f"2026-{number:02d}-{rnd.randint(1, 28):02d}", tea := rnd.choice(list(TEAS)), qty := rnd.randint(1, 5), TEAS[tea], qty * TEAS[tea]]
                for _ in range(orders)]
        got = sum(r[4] for r in rows)
        if got == total or total is None and got < 1650:
            return sorted(rows)


ORDERS = [r for m in range(3, 13) for r in (month(m, 50, 1736) if m == 10 else month(m, 50))]
TOTALS = {m: sum(r[4] for r in ORDERS if int(r[0][5:7]) == m) for m in range(3, 13)}
assert len(ORDERS) == 500 and max(TOTALS, key=TOTALS.get) == 10 and TOTALS[10] == 1736
with SHEET.open("w", encoding="utf-8-sig", newline="") as f:
    csv.writer(f).writerows([["Order", "Date", "Tea", "Quantity", "Unit price", "Revenue"], *([1001 + i, *r] for i, r in enumerate(ORDERS))])

old = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "excel.exe"}
seen = {}


def watch():
    while True:
        for p in psutil.process_iter(["name", "create_time"]):
            if (p.info["name"] or "").lower() == "excel.exe" and p.pid not in old:
                seen.setdefault("excel", p.info["create_time"])
        time.sleep(0.2)


def charted():
    """The numbers in the saved workbook's bar chart."""
    if not BOOK.exists():
        return None
    with zipfile.ZipFile(BOOK) as z:
        for name in z.namelist():
            if re.fullmatch(r"xl/charts/chart\d+\.xml", name) and "barChart" in (xml := z.read(name).decode("utf-8")):
                values = re.search(r"<c:val>.*?</c:val>", xml, re.S)
                return [round(float(v)) for v in re.findall(r"<c:v>([-\d.E+]+)</c:v>", values[0])] if values else []
    return None


threading.Thread(target=watch, daemon=True).start()
close_app = show_app()
agent = CliAgentAdapter(fast=True)
try:
    turn(agent, "Call list_packs once, then say ready.")
    start, events = turn(
        agent, f"\"{SHEET}\" (a file I gave you) holds 500 orders of a tea shop. Open it in Excel on a hidden desktop, find the month with the highest "
        f"revenue and make a bar chart of the revenue by month. Work in Excel. Save it as an Excel workbook: \"{BOOK}\". Then tell me the month "
        "and its revenue.", limit_s=420)
    end = time.time()
finally:
    agent.stop()
    close_app()
(RUN / "events.txt").write_text("\n".join(f"{e.kind} {e.tool or ''} {e.text or ''} {e.data}" for e in events), encoding="utf-8")
said = ([e.text for e in events if e.kind == "done"] or [""])[-1] or ""
bars = charted()
answer = "Oct" in said and re.search(r"1,?736", said) is not None
right = bars is not None and sorted(b for b in bars) == sorted(TOTALS.values())
saved = BOOK.stat().st_mtime if BOOK.exists() else None
print("orders: " + (f"{saved - seen.get('excel', start):.1f} s from Excel's start to the saved chart, {saved - start:.1f} s from the message, "
                    if saved else "NO workbook, ") + f"{end - start:.1f} s to the agent's last word, answer right {answer}, chart right {right}, "
      f"model {agent_settings().model}, {about(events)}")
print("bars", bars, "wanted", list(TOTALS.values()))
print("it said:", said[:600])
print("commands:", [str(e.data.get("input"))[:300] for e in events if e.kind == "tool_call" and e.tool == "run_command"])
sys.stdout.flush()
os._exit(0 if answer and right else 1)
