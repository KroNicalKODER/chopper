"""How soon Chopper notices a new file in a folder it watches (core/changes.py), also in a folder made later: median under 0.5 s.
Run: python probes/verify_watch_speed.py
"""
import statistics
import sys
import tempfile
import time
from pathlib import Path

from chopper.core.changes import signal

root, took = Path(tempfile.mkdtemp()), []
sig = signal(root)
for i in range(8):
    time.sleep(2)
    folder = root / f"made_{i // 2}"
    seen, at = sig.n, time.monotonic()
    folder.mkdir(exist_ok=True)
    (folder / f"{i}.json").write_text("x")
    sig.wait(seen, 10)
    took.append(time.monotonic() - at)
fine = statistics.median(took) < 0.5
print(f"{'PASS' if fine else 'FAIL'}: a new file is noticed (ms: {[round(1000 * t) for t in took]})\n{int(fine)}/1 checks passed")
sys.exit(not fine)
