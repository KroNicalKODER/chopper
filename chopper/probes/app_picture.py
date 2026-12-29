"""A picture of the Chopper app while its browser shows a page: artifacts/app_<system>.png. For systems nobody can look at.
Run: python probes/app_picture.py
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "artifacts"
OUT.mkdir(exist_ok=True)
d = tempfile.mkdtemp()
os.environ.update(CHOPPER_DATA_DIR=d, CHOPPER_LOGS_DIR=d + "/logs", CHOPPER_VIEWER_LOCK="false", CHOPPER_VIEWER_PORT="8831",
                  CHOPPER_AGENT_ADAPTER="stub", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_SCREENS_HANDOVER="false")
from playwright.sync_api import sync_playwright  # noqa: E402

from chopper.surfaces.browser import surface  # noqa: E402

app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"])
try:
    started = time.monotonic()
    while time.monotonic() - started < 60:
        try:
            socket.create_connection(("127.0.0.1", 8831), 2).close()
            break
        except OSError:
            time.sleep(0.2)
    print(f"the app answered after {time.monotonic() - started:.1f} s")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 850})
        page.goto("http://127.0.0.1:8831/")
        opened = surface.navigate("https://www.rpachallenge.com/", "main")
        time.sleep(9)
        page.screenshot(path=str(OUT / f"app_{sys.platform}.png"))
        browser.close()
    print("page opened:", opened["ok"], opened["error"] or "")
finally:
    surface.shutdown()
    app.terminate()
