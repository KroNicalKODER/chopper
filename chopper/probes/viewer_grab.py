"""Grab one frame from the running live viewer: python probes/viewer_grab.py <desktop> <out.jpg>"""
import sys
import time
import urllib.request

import os
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.viewer import settings

desktop, out = sys.argv[1], sys.argv[2]
resp = urllib.request.urlopen(f"http://{settings.HOST}:{settings.PORT}/stream?desktop={desktop}", timeout=30)
buf, start = b"", time.time()
while buf.count(b"\xff\xd9") < 3 and time.time() - start < 25:
    buf += resp.read(65536)
end = buf.rindex(b"\xff\xd9") + 2
jpg = buf[buf.rindex(b"\xff\xd8", 0, end):end]
open(out, "wb").write(jpg)
print("frame bytes", len(jpg), "->", out)
