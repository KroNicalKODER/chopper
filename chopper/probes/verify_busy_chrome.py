"""A busy computer: Chopper's Chrome is frozen for some seconds and must not be lost (before 2026-12-31 Chopper took it for gone
after 1 s, deleted its address and started a second Chrome, which only handed over; every later action failed).
Google Chrome on a scratch profile, no window. Run: .\\.venv\\Scripts\\python.exe probes\\verify_busy_chrome.py   (cwd = chopper/)
"""
import os
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_busy_chrome")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_BROWSER_MODE="chrome", CHOPPER_BROWSER_HEADLESS="true",
                  CHOPPER_BROWSER_PERSISTENT="true", CHOPPER_BROWSER_EXTENSION="false", CHOPPER_BROWSER_CHROME_PROFILE_DIR=str(RUN / "chrome_profile"),
                  CHOPPER_BROWSER_ANSWER_TIMEOUT_S="6", CHOPPER_BROWSER_START_TIMEOUT_S="8")
from chopper.surfaces.browser import surface  # noqa: E402

CHECKS: list[bool] = []


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


def endpoint():
    """(address or error, seconds), as an action that needs the browser asks for it."""
    t = time.monotonic()
    try:
        out = surface._OWNER_EXEC.submit(surface._endpoint).result(timeout=90)
    except Exception as e:
        out = e
    print("  ", str(out)[:160], f"{time.monotonic() - t:.1f} s", flush=True)
    return out


def main_chrome():
    return next(p for p in surface._profile_procs() if "--type=" not in " ".join(p.info["cmdline"]) and "--remote-debugging-port" in " ".join(p.info["cmdline"]))


try:
    first = endpoint()
    check("Chrome starts and answers", isinstance(first, str))
    chrome = main_chrome()
    chrome.suspend()
    threading.Timer(3, chrome.resume).start()
    check("frozen for 3 s: the same Chrome is used, no second one", endpoint() == first and main_chrome().pid == chrome.pid)
    chrome.suspend()
    out = endpoint()
    check("frozen for longer: an error that says it is busy", "does not answer" in str(out))
    chrome.resume()
    check("after that it is found again", endpoint() == first and main_chrome().pid == chrome.pid)
    chrome.kill()
    out = endpoint()
    check("a Chrome that is really gone is started anew", isinstance(out, str) and main_chrome().pid != chrome.pid)
finally:
    for p in surface._profile_procs():
        try:
            p.kill()
        except Exception:
            pass
print(f"{sum(CHECKS)}/{len(CHECKS)}", flush=True)
os._exit(0 if len(CHECKS) == 5 and all(CHECKS) else 1)
