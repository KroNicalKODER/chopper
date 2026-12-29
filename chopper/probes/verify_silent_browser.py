"""Chopper's private Chromium, standing on a still page, asks nobody on the internet for anything (its own net log, 30 s).
The full browser, not the small headless one: they differ (2026-12-29). A real window with CHOPPER_BROWSER_HEADLESS=false.
Run: python probes/verify_silent_browser.py
"""
import collections
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from chopper.core.privacy import browser_args

d = Path(tempfile.mkdtemp())
with sync_playwright() as pw:
    c = pw.chromium.launch_persistent_context(str(d / "profile"), channel="chromium", args=[*browser_args(()), f"--log-net-log={d / 'net.json'}"],
                                              headless=os.environ.get("CHOPPER_BROWSER_HEADLESS", "true") != "false")
    c.new_page().set_content("<p>still</p>")
    time.sleep(30)
    c.close()
asked = collections.Counter(re.findall(r'"url":"(https?://[^/"]+)', (d / "net.json").read_text(encoding="utf-8", errors="replace")))
out = {u: n for u, n in asked.items() if "//127.0.0.1" not in u and u != "https://dns.google"}
print(f"{'FAIL' if out or not asked else 'PASS'}: an idle Chromium asks nobody (outside: {out}, all: {dict(asked)})")
print(f"{int(not out and bool(asked))}/1 checks passed")
sys.exit(bool(out) or not asked)
