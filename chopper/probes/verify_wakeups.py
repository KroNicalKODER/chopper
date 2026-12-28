"""Chopper waits to be woken instead of looking again and again: a click acts at once, a waiting agent is told at once, and an
idle app hardly wakes up. No model, no browser. Run: .\\.venv\\Scripts\\python.exe probes\\verify_wakeups.py   (cwd = chopper/)
"""
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_wakeups")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_VIEWER_LOCK="false", CHOPPER_VIEWER_PORT="8811", CHOPPER_DB=str(RUN / "chopper.db"),
                  CHOPPER_VAULT_DB=str(RUN / "vault.db"), CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_AGENT_ADAPTER="stub", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_BROWSER_PERSISTENT="false")
from chopper.core import usertasks, workers  # noqa: E402

CHECKS: list[bool] = []


def check(name, cond, note=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name} ({note})", flush=True)


def main():
    acted, told = [], []
    for i in range(12):
        done = threading.Event()
        t = usertasks.create("approve", f"agent:{os.getpid()}", f"step {i}", {"approve": lambda _t: done.set() or {"ok": True}})
        waiting = threading.Thread(target=lambda: (usertasks.wait([t.id], 20), told.append(time.monotonic())))
        waiting.start()
        time.sleep(0.25 + i * 0.07)
        at = time.monotonic()
        usertasks.decide(t.id, "approve")
        assert done.wait(20)
        acted.append(time.monotonic() - at)
        waiting.join()
        told[-1] -= at
    a, w = (1000 * statistics.median(x) for x in (acted, told))
    check("1 Approve acts at once, the waiting agent is told at once", max(acted) < 0.4 and max(told) < 0.6,
          f"median {a:.0f} ms and {w:.0f} ms, slowest {1000 * max(acted):.0f} and {1000 * max(told):.0f}")

    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(), stdout=subprocess.DEVNULL,
                           stderr=open(RUN / "viewer_stderr.log", "w"))
    try:
        time.sleep(9)
        procs = [psutil.Process(app.pid), *psutil.Process(app.pid).children(recursive=True)]
        count = lambda: sum(p.num_ctx_switches().voluntary for p in procs)  # noqa: E731
        cpu = lambda: sum(sum(p.cpu_times()[:2]) for p in procs)  # noqa: E731
        n, c = count(), cpu()
        time.sleep(20)
        rate = (count() - n) / 20
        check("2 the idle app with no page open hardly wakes up", rate < 4, f"{rate:.1f} wake-ups/s, {100 * (cpu() - c) / 20:.2f} % of a core")

        w = workers.save(workers.Worker(id="w1", title="t", task="hello", requested_by=os.getpid()))
        at = time.monotonic()
        while workers.get("w1").state == "queued" and time.monotonic() - at < 20:
            time.sleep(0.01)
        check("3 a background agent starts at once", time.monotonic() - at < 1.0, f"{1000 * (time.monotonic() - at):.0f} ms")
        while workers.get("w1").state not in workers.FINAL and time.monotonic() - at < 20:
            time.sleep(0.05)
        check("4 and finishes", workers.get(w.id).state == "done", workers.get(w.id).state)
        log = (RUN / "viewer_stderr.log").read_text().strip()
        check("5 nothing went wrong in the app", not log, log[-200:] or "empty log")
    finally:
        app.terminate()
    print(f"\n{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    sys.exit(0 if all(CHECKS) else 1)


if __name__ == "__main__":
    main()
