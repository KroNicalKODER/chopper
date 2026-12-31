"""Process runner: argv lists only, never a shell string."""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import threading
from typing import Any

from ...core.errors import ChopperError, Code
from ...core import clips, eventlog
from ...core.osys import kill_tree
from ...core.redaction import get_redactor
from ...core.result import err, ok
from . import policy

_cmd_seq = itertools.count(1)
_PID = os.getpid()  # the feed file is shared by every server process; ids must not collide

DEFAULT_TIMEOUT = 120.0
MAX_OUTPUT_CHARS = 60_000
KILL_WAIT_S = 5.0  # for the output of a killed command

_running: set[subprocess.Popen] = set()
_lock = threading.Lock()


def _trim(text: str | None) -> str:
    text = get_redactor().redact(text) or ""
    if len(text) > MAX_OUTPUT_CHARS:
        return text[:MAX_OUTPUT_CHARS] + f"\n...[truncated {len(text) - MAX_OUTPUT_CHARS} chars]"
    return text


def approval_reason(what: str, verdict: dict[str, Any]) -> str:
    return f"{what} {'; '.join(f['reason'] for f in verdict['findings'])} (risk {verdict['risk']})"


def approval_details(what: str, safe_argv: list[str], verdict: dict[str, Any],
                     screen: str | None = None) -> dict[str, Any]:
    """The APPROVAL error details mcp/guarded.py turns into the user's approve task: target and impact."""
    return {"reason": approval_reason(what, verdict), "screen": screen or f"agent:{os.getpid()}",
            "detail": {"command": " ".join(safe_argv), "risk": verdict["risk"],
                       "rules": ", ".join(f["rule"] for f in verdict["findings"])}}


def run_command(
    argv: list[str],
    cwd: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    approved: bool = False,
    data: dict[str, str] | None = None,
    keep_as: str = "",
) -> dict[str, Any]:
    """data: texts for the program, one JSON object on its stdin. keep_as: what it printed becomes {{copied:<keep_as>}}."""
    if keep_as and not clips.NAME_RE.fullmatch(keep_as):
        return err(Code.POLICY, "keep_as: lowercase letters, digits and '_', like 'prices'")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return err(Code.POLICY, "argv must be a non-empty list of strings")

    redactor = get_redactor()
    try:
        argv = redactor.resolve_argv(argv)  # inbound: {{TYPE_n}} -> real value, in-process only
        given = json.dumps({k: redactor.resolve(v) for k, v in data.items()}) if data else None
    except ChopperError as exc:
        return err(exc.code, exc.message, exc.details)

    verdict = policy.classify(argv)
    safe_argv = redactor.redact_argv(argv)  # never echo resolved values back
    if verdict["requires_approval"] and not approved:
        eventlog.emit("cmd", id=f"{_PID}:{next(_cmd_seq)}", argv=safe_argv, cwd=cwd, blocked=True,
                      risk=verdict["risk"])
        return err(Code.APPROVAL, approval_reason("running this command", verdict),
                   approval_details("running this command", safe_argv, verdict), resolved_by="command_policy")

    cid = f"{_PID}:{next(_cmd_seq)}"
    eventlog.emit("cmd", id=cid, argv=safe_argv, cwd=cwd)
    proc = None
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE if given else subprocess.DEVNULL,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"} if given or keep_as else None,  # a program's text arrives as it wrote it
            shell=False,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        with _lock:
            _running.add(proc)
        try:
            stdout, stderr = proc.communicate(given, timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            try:
                stdout, stderr = proc.communicate(timeout=KILL_WAIT_S)
            except subprocess.TimeoutExpired as left:  # a program it left behind still holds the output
                stdout, stderr = (v.decode("utf-8", "replace") if isinstance(v, bytes) else v or "" for v in (left.stdout, left.stderr))
            out, errout = _trim(stdout), _trim(stderr)
            eventlog.emit("out", id=cid, exit_code=None, stdout=out, stderr=errout, timed_out=True)
            return err(
                Code.TIMEOUT,
                f"command exceeded {timeout}s and was killed",
                {
                    "argv": safe_argv,
                    "stdout": out,
                    "stderr": errout,
                    "policy": verdict,
                },
                resolved_by="subprocess_timeout",
            )

        result = {
            "argv": safe_argv,
            "exit_code": proc.returncode,
            "stdout": _trim(stdout),
            "stderr": _trim(stderr),
            "policy": verdict,
            "cwd": cwd,
        }
        eventlog.emit("out", id=cid, exit_code=proc.returncode, stdout=result["stdout"],
                      stderr=result["stderr"])
        if proc.returncode != 0:
            return err(
                Code.POLICY if verdict["requires_approval"] else Code.INTERNAL,
                f"command exited with code {proc.returncode}",
                result,
                resolved_by="subprocess_exit_code",
            )
        if keep_as:
            clips.put(keep_as, stdout)
            result["kept_as"] = keep_as
        return ok(result, resolved_by="subprocess_exit_code")
    except FileNotFoundError:
        return err(Code.POLICY, f"executable not found: {safe_argv[0]!r}", {"argv": safe_argv})
    except OSError as exc:
        return err(Code.INTERNAL, f"{type(exc).__name__}: {exc}", {"argv": safe_argv})
    finally:
        if proc is not None:
            with _lock:
                _running.discard(proc)


def cancel_running() -> int:
    """Kill every command still running. Returns how many were killed."""
    with _lock:
        procs = list(_running)
    killed = 0
    for proc in procs:
        try:
            kill_tree(proc)
            killed += 1
        except Exception:
            pass
    return killed
