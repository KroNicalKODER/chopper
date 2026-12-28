"""The RPA Challenge (https://www.rpachallenge.com/), a public test for automation tools: 10 people from the site's own Excel file into
a form of 7 fields that change places after every submit. The site checks the 70 values and measures the time itself.
Chopper records one practice round (the site allows them before Start), then replays it for every row of the Excel file, without AI.
Real minimized Chrome on a scratch profile, shown in the Chopper app. This script stands in for the user: it approves every Submit
at once, so the site's time holds no time for a person's click.
Run: .\\.venv\\Scripts\\python.exe probes\\bench_rpa_challenge.py [--runs 3]   (cwd = chopper/)
"""
import asyncio
import json
import os
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_bench_rpa_challenge")
(RUN / "logs").mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_MODE="chrome",
                  CHOPPER_BROWSER_HEADLESS="false", CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false",
                  CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "profile"), CHOPPER_SCREENS_HANDOVER="false",
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8852")

import bench_agent  # noqa: E402

close_app = bench_agent.show_app()

from chopper.core import usertasks  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

URL = "https://www.rpachallenge.com/"
PRACTICE = {"First Name": "Asha", "Last Name": "Rao", "Company Name": "Example Tea Shop", "Role in Company": "Buyer",
            "Address": "12 Example Street", "Email": "asha.rao@example.com", "Phone Number": "5550100123"}
KEYS = {f: f.lower().replace(" ", "_") for f in PRACTICE}
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def rows(path):
    """The rows of the site's Excel file as {column title: value}."""
    with zipfile.ZipFile(path) as z:
        words = ["".join(t.text or "" for t in si.iter(NS + "t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        sheet = ET.fromstring(z.read(next(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))))
    table = []
    for r in sheet.iter(NS + "row"):
        cells = {}
        for c in r.iter(NS + "c"):
            v = c.find(NS + "v")
            if v is not None and v.text:
                cells[re.match("[A-Z]+", c.get("r"))[0]] = words[int(v.text)] if c.get("t") == "s" else v.text
        table.append(cells)
    head = {k: v.strip() for k, v in table[0].items()}
    return [{head[k]: v.strip() for k, v in r.items() if k in head} for r in table[1:] if r]


def approver(stop, count):
    """The user's click on Approve, for this site's Submit button only."""
    while not stop.is_set():
        for t in usertasks.open_tasks():
            if t.kind == "approve" and t.state == "pending" and t.id not in count and "'Submit'" in t.reason:
                count.append(t.id)
                usertasks.decide(t.id, "approve")
        time.sleep(0.01)


async def main():
    s = build_server()
    stop, approved = threading.Event(), []
    threading.Thread(target=approver, args=(stop, approved), daemon=True).start()

    async def call(name, **args):
        out = json.loads((await s.call_tool(name, args)).content[0].text)
        if not out["ok"] and (out["error"] or {}).get("code") != "APPROVAL":
            raise SystemExit(f"{name}: {out['error']}")
        return out

    async def ref(word, window, kind):
        found = await call("find_elements", target={"surface": "browser", "window": window}, keywords=[word])
        return next(m["ref"] for m in found["data"]["results"][0]["matches"] if f'{kind} "' in m["path"].rsplit(" > ", 1)[-1])

    async def press(word, window, kind="button"):
        out = await call("browser_click", ref=await ref(word, window, kind), window=window)
        if not out["ok"]:
            await call("wait_for_user_tasks", timeout_s=20)
        return out
    report = {"site": URL, "date": time.strftime("%Y-%m-%d"), "runs": []}
    try:
        await call("browser_navigate", url=URL, window="excel")
        got = await press("Download Excel", "excel", "link")
        files, end = got["data"].get("downloads") or [], time.time() + 60
        while not files and time.time() < end:  # a slow start of the download
            await asyncio.sleep(0.5)
            files = surface._run("excel", lambda w: {"ok": True, "files": list(w.downloads)})["files"]
        people = rows(files[0])
        print(f"{len(people)} people in the site's Excel file, columns {list(people[0])}", flush=True)
        await call("browser_close", window="excel")

        t0 = time.perf_counter()
        await call("record_start", slug="challenge", title="one person into the RPA Challenge form",
                   params={KEYS[f]: v for f, v in PRACTICE.items()})
        await call("browser_navigate", url=URL, window="practice")
        for f, v in PRACTICE.items():
            await call("browser_type", ref=await ref(f, "practice", "textbox"), text=v, window="practice")
        await press("Submit", "practice")
        saved = await call("record_stop")
        report["recorded_s"] = round(time.perf_counter() - t0, 1)
        print(f"recorded one practice round in {report['recorded_s']} s: {json.dumps(saved['data'])[:200]}", flush=True)
        await call("browser_close", window="practice")

        for n in range(1, (int(sys.argv[sys.argv.index("--runs") + 1]) if "--runs" in sys.argv else 3) + 1):
            win = f"run{n}"
            await call("browser_navigate", url=URL, window=win)
            await press("Start", win)
            t0 = time.perf_counter()
            for p in people:
                await call("replay", slug="challenge", params={KEYS[f]: p[f] for f in PRACTICE}, window=win)
            took = time.perf_counter() - t0

            def result(w):
                w.page.screenshot(path=str(RUN / f"result_{n}.png"))
                return {"ok": True, "text": w.page.inner_text("body")}
            text = surface._run(win, result)["text"]
            said = re.search(r"success rate is (\d+)% \( ?(\d+) out of (\d+) fields\) in (\d+) milliseconds", text)
            report["runs"].append({"site_says": said[0] if said else None, "right": said and int(said[2]), "of": said and int(said[3]),
                                   "site_ms": said and int(said[4]), "our_clock_s": round(took, 1), "ai_calls": 0})
            print(f"run {n}: {report['runs'][-1]}", flush=True)
            if not said:
                print(text[-600:])
            await call("browser_close", window=win)
    finally:
        stop.set()
        report["submits_approved_by_the_script"] = len(approved)
        (RUN / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        await asyncio.to_thread(surface.shutdown)
        close_app()
    good = report["runs"] and all(r["right"] == r["of"] == 70 for r in report["runs"])
    print(f"{'all right' if good else 'NOT all right'}  {RUN}", flush=True)
    os._exit(0 if good else 1)


asyncio.run(main())
