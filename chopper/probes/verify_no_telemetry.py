"""No telemetry: every Chopper process and child carries the opt-out switches, and Chopper's browser stays off the net.

1) `import chopper` forces the switches even over a parent env that says otherwise.
2) A hidden-desktop worker and 3) the hosted agent CLI (started, no message sent, so no model call) carry them,
read from their real process environment. 4) Chopper's browser on a local page for 30 s opens no TCP connection to a
non-loopback address other than this machine's configured DNS servers (port 53, or 443 for Edge's encrypted DNS).
Run: .\\.venv\\Scripts\\python.exe probes\\verify_no_telemetry.py   (cwd = chopper/)
"""
import functools
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_no_telemetry")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["DISABLE_TELEMETRY"] = "0"  # a parent that wants telemetry on: Chopper must still force it off

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.core.privacy import NO_TELEMETRY_ENV  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(name, cond, detail=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f"  ({detail})" if detail and not cond else ""))


def missing(env: dict) -> dict:
    return {k: env.get(k) for k, v in NO_TELEMETRY_ENV.items() if env.get(k) != v}


def dns_servers() -> set[str]:
    out = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-DnsClientServerAddress).ServerAddresses"],
                         capture_output=True, text=True).stdout
    return {line.strip() for line in out.splitlines() if line.strip()}


def main():
    check("import chopper forces every switch (parent said DISABLE_TELEMETRY=0)", not missing(dict(os.environ)),
          missing(dict(os.environ)))

    from chopper.surfaces.desktop import session as sessions
    sess = sessions.start_session()
    try:
        env = psutil.Process(sess.describe()["worker_pid"]).environ()
        check("hidden-desktop worker carries the switches", not missing(env), missing(env))
    finally:
        sessions.end_session(sess.session_id)

    from chopper.agent.cli_agent import CliAgentAdapter
    agent = CliAgentAdapter()
    proc = agent._start()  # no message is written: the CLI waits on stdin, no model call
    try:
        time.sleep(3)
        env = psutil.Process(proc.pid).environ()
        check("hosted agent CLI carries the switches", not missing(env), missing(env))
    finally:
        agent._proc = proc
        agent.stop()

    web = RUN / "web"
    web.mkdir()
    (web / "index.html").write_text("<!doctype html><title>local</title><p>offline page</p>", encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(web)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    from chopper.surfaces.browser import surface
    nav = surface.navigate(f"http://127.0.0.1:{httpd.server_port}/index.html")
    check("browser opened the local page", nav["ok"])
    remote, edges, dns = set(), set(), dns_servers()
    for _ in range(30):
        time.sleep(1)
        for p in psutil.Process().children(recursive=True):
            try:
                if p.name().lower() not in ("msedge.exe", "chrome.exe", "chrome-headless-shell.exe"):
                    continue
                edges.add(p.pid)
                for c in p.net_connections(kind="inet"):
                    local = c.raddr and (c.raddr.ip.startswith("127.") or c.raddr.ip in ("::1", "0.0.0.0", "::"))
                    is_dns = c.raddr and c.raddr.ip in dns and c.raddr.port in (53, 443)
                    if c.raddr and not local and not is_dns:
                        remote.add(f"{c.raddr.ip}:{c.raddr.port}")
            except psutil.Error:
                continue
    surface.close()
    httpd.shutdown()
    check(f"Browser ({len(edges)} processes) contacted nothing but the system DNS ({sorted(dns)}) in 30 s",
          edges and not remote, remote)
    (RUN / "result.json").write_text(json.dumps({"checks": CHECKS, "remote": sorted(remote)}, indent=2), encoding="utf-8")
    passed = sum(ok for _, ok in CHECKS)
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
