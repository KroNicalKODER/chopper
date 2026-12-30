"""Runs a Chop once per row of values, for the app's Run form (viewer/form_runs.py). No model, no MCP.

stdin: one line {"slug", "rows": [{input: value}]}, later a line to stop; its end stops too (the app was closed).
stdout: the last line is [{"ok", "run_id", "text"}], one per row.
"""
import json
import os
import sys
import threading

from ..core.paths import ensure_dirs


def main() -> None:
    ensure_dirs()
    told, sys.stdout = sys.stdout, sys.stderr  # nothing else may get between the lines
    asked = open(os.dup(0), encoding="utf-8")
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)  # a thread waiting on the real stdin blocks everything that looks at it (Windows)
    job = json.loads(asked.readline())
    from . import tools_chops
    from .server import _cleanup, build_server
    build_server()
    stop = threading.Event()

    def listen() -> None:
        asked.readline()
        stop.set()
        tools_chops.replayer.cancel(tools_chops._store())
    threading.Thread(target=listen, daemon=True).start()
    try:
        out = tools_chops.run_many([tools_chops.ReplayItem(slug=job["slug"], params=row or None) for row in job["rows"]], stop.is_set)
        done = [{"ok": r["ok"] and r["state"] != "cancelled", "run_id": r["run_id"],
                 "text": "stopped before its next step" if r["state"] == "cancelled" else (r["error"] or {}).get("message", "")} for r in out]
    finally:
        _cleanup()
    print(json.dumps(done), file=told, flush=True)


if __name__ == "__main__":
    main()
