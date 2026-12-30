"""Background worker agents (user decision 2026-11-04): the main hosted agent splits a job and asks the Chopper app to
start workers; each worker is its own agent process with its own Chopper MCP server, so its windows, sessions and
tasks never mix with another's. The Chopper app (viewer/workers.py) runs at most AgentSettings.max_workers at once.

Requests, states and findings go through core/agent_ipc.py, shared by the MCP servers and the Chopper app.
"""
from __future__ import annotations

import os
import time
import uuid

from .agent_ipc import Finding, Worker, ipc
from .settings import agent_settings

FINAL = {"done", "stopped", "failed"}
ID_ENV = "CHOPPER_AGENT_WORKER_ID"
ROLE_ENV = "CHOPPER_AGENT_ROLE"  # "worker" in a worker's processes: it may not start workers itself


def save(w: Worker) -> Worker:
    w = w.model_copy(update={"updated": time.time()})
    ipc().save(w)
    return w


def get(worker_id: str) -> Worker | None:
    return ipc().get(worker_id)


def all_workers() -> list[Worker]:
    return ipc().all()


def request(title: str, task: str) -> Worker:
    return save(Worker(id=f"w{uuid.uuid4().hex[:6]}", title=title.strip()[:80], task=task.strip(),
                       requested_by=os.getpid(), ai=agent_settings().id))


def add_finding(worker_id: str, text: str) -> None:
    ipc().add_finding(worker_id, Finding(text=text))


def findings(worker_id: str) -> list[Finding]:
    return ipc().findings(worker_id)


def clear_old() -> None:
    """Findings can hold names: those of workers that ended long ago are deleted."""
    before = time.time() - agent_settings().worker_keep_days * 86400
    for w in all_workers():
        if w.state in FINAL and w.updated < before:
            ipc().remove(w.id)


def is_worker() -> bool:
    return os.environ.get(ROLE_ENV) == "worker"
