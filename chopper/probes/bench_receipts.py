"""The receipts test of AIDB's Skydive report (ai-data-base.com/archives/165339, Mac, December 2026): three fictional receipt PDFs
into a new table with date, vendor, amount before tax, tax and total, a total row at the end, saved as a CSV in a folder that does
not exist yet; 1 min 22 s from the new table to the finished CSV. Shops, dates and totals are theirs, the single items are not
published and invented here. Theirs used Apple Numbers, this one Excel on a hidden desktop. Costs usage.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_receipts.py   (cwd = chopper/; CHOPPER_AGENT_MODEL picks the model)
"""
import csv
import io
import os
import sys
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_receipts")
UPLOADS = RUN / "uploads" / "receipts"
UPLOADS.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DATA_DIR=str(RUN / "data"),
                  CHOPPER_ARTIFACTS_DIR=str(RUN / "files"), CHOPPER_PROFILE_UPLOADS_DIR=str(RUN / "uploads"),
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8869")

import psutil  # noqa: E402
from bench_agent import about, show_app, turn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from chopper.agent.cli_agent import CliAgentAdapter  # noqa: E402
from chopper.core.settings import agent_settings  # noqa: E402

CSV_FILE = RUN / "Documents" / "skydive-work" / "経費" / "2026-12" / "経費_2026-12.csv"
RECEIPTS = {
    "receipt_1.pdf": ("株式会社あおぞら文具", "発行日 2026-12-03", ["コピー用紙 A4 5箱 6,000円", "ボールペン 10本 2,500円", "ファイル 10冊 5,000円"],
                      ["小計（税抜） 13,500円", "消費税（10%） 1,350円", "合計（税込） 14,850円"]),
    "receipt_2.pdf": ("みどり珈琲ロースタリー株式会社", "発行日 令和8年12月8日", ["コーヒー豆 ※ 3,800円", "紙カップ 2,200円", "※は軽減税率（8%）対象"],
                      ["8%対象（税抜） 3,800円 消費税 304円", "10%対象（税抜） 2,200円 消費税 220円", "合計（税込） 6,524円"]),
    "receipt_3.pdf": ("株式会社みなと会議室サービス", "発行日 2026年12月12日", ["会議室利用料 4時間 24,200円（税込）", "プロジェクター 3,080円（税込）"],
                      ["合計（税込） 27,280円", "（内消費税 10% 2,480円）"]),
}
WANT = [["2026-12-03", "株式会社あおぞら文具", "13500", "1350", "14850"], ["2026-12-08", "みどり珈琲ロースタリー株式会社", "6000", "524", "6524"],
        ["2026-12-12", "株式会社みなと会議室サービス", "24800", "2480", "27280"], ["合計", "", "44300", "4354", "48654"]]
with sync_playwright() as pw:
    page = pw.chromium.launch().new_page()
    for name, (shop, date, items, sums) in RECEIPTS.items():
        page.set_content("<body style='font:16px Yu Gothic,sans-serif;padding:40px'><h1>領収書</h1>" + f"<h2>{shop}</h2><p>{date}</p><hr>"
                         + "".join(f"<p>{x}</p>" for x in items) + "<hr>" + "".join(f"<p><b>{x}</b></p>" for x in sums))
        page.pdf(path=str(UPLOADS / name), format="A5")

old = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "excel.exe"}
seen = {}


def watch():
    while True:
        for p in psutil.process_iter(["name", "create_time"]):
            if (p.info["name"] or "").lower() == "excel.exe" and p.pid not in old:
                seen.setdefault("excel", p.info["create_time"])
        time.sleep(0.2)


threading.Thread(target=watch, daemon=True).start()
close_app = show_app()
agent = CliAgentAdapter(fast=True)
try:
    turn(agent, "Call list_packs once, then say ready.")
    files = ", ".join(f'"{UPLOADS / n}"' for n in RECEIPTS)
    start, events = turn(
        agent, f"Copy these three receipts (files I gave you): {files} into a new table in Excel, one row each, with the columns 日付, 取引先, 税抜金額, "
        "消費税, 税込金額. Dates as YYYY-MM-DD in the Gregorian calendar, amounts without tax, tax and total as numbers. Add a total row "
        f"(合計) at the end. Then save it from Excel as a CSV (UTF-8): \"{CSV_FILE}\"; create the folder if it is missing. Work in Excel, do not write "
        "the file any other way.", limit_s=420)
    end = time.time()
finally:
    agent.stop()
    close_app()
(RUN / "events.txt").write_text("\n".join(f"{e.kind} {e.tool or ''} {e.text or ''} {e.data}" for e in events), encoding="utf-8")
if not CSV_FILE.exists():
    print(f"receipts: NO CSV after {end - start:.1f} s, model {agent_settings().model}, {about(events)}")
else:
    try:
        text = CSV_FILE.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = CSV_FILE.read_bytes().decode("mbcs", "replace")
    rows = [[c.strip().replace(",", "") for c in r] for r in csv.reader(io.StringIO(text)) if any(r)]
    bad = sum(a != b for want, got in zip(WANT, rows[1:] + [[""] * 5] * 4) for a, b in zip(want, got + [""] * 5))
    done = CSV_FILE.stat().st_mtime
    print(f"receipts: {done - seen.get('excel', start):.1f} s from Excel's start to the CSV, {done - start:.1f} s from the message, {end - start:.1f} s "
          f"to the agent's last word, {20 - bad} of 20 cells right, {len(rows)} rows, model {agent_settings().model}, {about(events)}")
    print(text)
said = [e.text for e in events if e.kind == "done"]
print("it said:", (said or [""])[-1][:500])
calls = [str(e.data.get("input")) for e in events if e.kind == "tool_call" and e.tool == "run_command"]
print("commands:", [c[:300] for c in calls])
sys.stdout.flush()
os._exit(0 if CSV_FILE.exists() and not bad else 1)
