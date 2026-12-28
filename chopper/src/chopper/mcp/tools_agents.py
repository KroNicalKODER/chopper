"""Background worker agents (core/workers.py): the main agent starts, watches and stops them through these tools."""
from __future__ import annotations

import os
import time
from typing import Any

from ..core import workers
from ..core.changes import signal
from ..core.errors import Code
from ..core.redaction.boundary import redact_result
from ..core.result import err, ok
from ..core.settings import agent_settings, tasks_settings


def _view(w: workers.Worker) -> dict[str, Any]:
    return {"worker_id": w.id, "title": w.title, "state": w.state, "step": w.step, "result": w.result}


def _mine() -> list[workers.Worker]:
    return [w for w in workers.all_workers() if w.requested_by == os.getpid()]


def register(server) -> None:
    @server.tool(
        name="start_worker",
        description=(
            "Start a background worker agent for one independent part of a job (e.g. one job application each). "
            "It is a separate agent with its own browser windows and desktops, so workers never disturb each other; "
            "the Chopper app shows each one with a Stop button. At most a few run at once (the rest queue). task must "
            "be complete on its own: what to do, the URL or post, what to report, and any facts it needs. Workers have "
            "the same guardrails: submits wait for the user. Returns data.worker_id; use wait_for_workers for results."
        ),
    )
    def start_worker(title: str, task: str) -> dict[str, Any]:
        if workers.is_worker():
            return err(Code.POLICY, "a worker cannot start workers; do the task yourself or report back")
        if not title.strip() or not task.strip():
            return err(Code.POLICY, "title and task must not be empty")
        w = workers.request(title, task)
        return redact_result(ok({**_view(w), "max_running": agent_settings().max_workers}))

    @server.tool(
        name="list_workers",
        description="List the workers you started: state (queued, running, waiting_user, done, stopped, failed), "
                    "current step and, when done, their summary.",
    )
    def list_workers() -> dict[str, Any]:
        return redact_result(ok({"workers": [_view(w) for w in _mine()]}))

    @server.tool(
        name="wait_for_workers",
        description=(
            "Wait until any of worker_ids (default: all yours) finishes (done, stopped or failed), or timeout_s. "
            "Returns every listed worker's state and summary. waiting_user means it waits for the user's approval or "
            "login: nothing to do for you."
        ),
    )
    def wait_for_workers(worker_ids: list[str] | None = None, timeout_s: float = 300.0) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, min(timeout_s, tasks_settings().wait_max_s))
        seen = {w.id: w.state for w in _mine() if worker_ids is None or w.id in worker_ids}
        while True:
            at = signal(workers.AGENT_DIR).n
            now = [w for w in _mine() if worker_ids is None or w.id in worker_ids]
            changed = [w for w in now if w.state in workers.FINAL and seen.get(w.id) not in workers.FINAL]
            if changed or time.monotonic() >= deadline or not now or all(w.state in workers.FINAL for w in now):
                return redact_result(ok({"workers": [_view(w) for w in now]}))
            signal(workers.AGENT_DIR).wait(at, min(deadline - time.monotonic(), tasks_settings().recheck_s))

    @server.tool(
        name="stop_worker",
        description="Stop one of your workers (or a queued one before it starts). Its windows and desktops close.",
    )
    def stop_worker(worker_id: str) -> dict[str, Any]:
        w = workers.get(worker_id)
        if w is None or w.requested_by != os.getpid():
            return err(Code.NOT_FOUND, "no such worker of yours")
        workers.save(w.model_copy(update={"stop_requested": True}))
        return ok({"worker_id": worker_id, "stop_requested": True})
