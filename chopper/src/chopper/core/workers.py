"""Background worker agents (user decision 2026-11-04): the main hosted agent splits a job and asks the Chopper app to
start workers; each worker is its own agent process with its own Chopper MCP server, so its windows, sessions and
tasks never mix with another's. The Chopper app (viewer/workers.py) runs at most AgentSettings.max_workers at once.

Requests and statuses are files under logs/agents/, shared by the MCP servers (requests, reads) and the Chopper app.
"""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .paths import LOGS_DIR
from .settings import agent_settings

AGENT_DIR = LOGS_DIR / "agents"
State = Literal["queued", "running", "waiting_user", "done", "stopped", "failed"]
FINAL = {"done", "stopped", "failed"}
ROLE_ENV = "CHOPPER_AGENT_ROLE"  # "worker" in a worker's processes: it may not start workers itself


class Worker(BaseModel):
    id: str
    title: str
    task: str
    requested_by: int  # pid of the MCP server that asked
    ai: str = ""  # the AI that asked; the worker is the same one
    state: State = "queued"
    step: str = ""  # what it is doing now (last tool or line)
    result: str = ""  # its final summary
    usage: dict = Field(default_factory=dict)  # spent, budget, percent, paused (agent/usage.py)
    stop_requested: bool = False
    created: float = Field(default_factory=time.time)
    updated: float = Field(default_factory=time.time)


def _path(worker_id: str) -> Path:
    return AGENT_DIR / f"{worker_id}.json"


def save(w: Worker) -> Worker:
    AGENT_DIR.mkdir(parents=True, exist_ok=True)
    w = w.model_copy(update={"updated": time.time()})
    tmp = _path(w.id).with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(w.model_dump_json(), encoding="utf-8")
    for attempt in range(40):  # Windows refuses the replace while another process reads the file
        try:
            os.replace(tmp, _path(w.id))
            return w
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)
    return w


def get(worker_id: str) -> Worker | None:
    try:
        return Worker.model_validate_json(_path(worker_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def all_workers() -> list[Worker]:
    out = []
    for p in AGENT_DIR.glob("*.json"):
        try:
            out.append(Worker.model_validate_json(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda w: w.created)


def request(title: str, task: str) -> Worker:
    return save(Worker(id=f"w{uuid.uuid4().hex[:6]}", title=title.strip()[:80], task=task.strip(),
                       requested_by=os.getpid(), ai=agent_settings().id))


def is_worker() -> bool:
    return os.environ.get(ROLE_ENV) == "worker"
