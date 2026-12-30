"""How the main agent, its background workers and the Chopper app exchange requests, states and findings (user decision 2026-12-30).

`AgentIpc` is the contract. The first implementation is files under logs/agents/; another one is a class with these methods and an entry in
BACKENDS. CHOPPER_AGENT_IPC names the ones in use: every one is written, the first is read.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from functools import cache
from pathlib import Path
from typing import Callable, Literal, Protocol

from pydantic import BaseModel, Field

from .changes import Signal, signal
from .paths import LOGS_DIR
from .settings import agent_settings
from .usertasks import read_file

State = Literal["queued", "running", "waiting_user", "done", "stopped", "failed"]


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
    restarts: int = 0  # it crashed and another agent went on with its findings
    stop_requested: bool = False
    created: float = Field(default_factory=time.time)
    updated: float = Field(default_factory=time.time)


class Finding(BaseModel):
    """One finished piece of a worker's task. Only ever added, so it survives whatever happens to the worker."""
    text: str
    at: float = Field(default_factory=time.time)


class AgentIpc(Protocol):
    def save(self, w: Worker) -> None: ...
    def get(self, worker_id: str) -> Worker | None: ...
    def all(self) -> list[Worker]: ...
    def add_finding(self, worker_id: str, finding: Finding) -> None: ...
    def findings(self, worker_id: str) -> list[Finding]: ...
    def remove(self, worker_id: str) -> None: ...
    def changed(self) -> Signal: ...


class FileIpc:
    """A state file per worker, replaced as a whole, and a findings file that only grows: one writer each."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _state(self, worker_id: str) -> Path:
        return self.folder / f"{worker_id}.json"

    def _found(self, worker_id: str) -> Path:
        return self.folder / f"{worker_id}.findings.jsonl"

    def save(self, w: Worker) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self._state(w.id).with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(w.model_dump_json(), encoding="utf-8")
        for attempt in range(40):  # Windows refuses the replace while another process reads the file
            try:
                return os.replace(tmp, self._state(w.id))
            except PermissionError:
                if attempt == 39:
                    raise
                time.sleep(0.05)

    def get(self, worker_id: str) -> Worker | None:
        return read_file(self._state(worker_id), Worker)

    def all(self) -> list[Worker]:
        return sorted(filter(None, (read_file(p, Worker) for p in self.folder.glob("*.json"))), key=lambda w: w.created)

    def add_finding(self, worker_id: str, finding: Finding) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self._found(worker_id), "a", encoding="utf-8") as f:
            f.write(finding.model_dump_json() + "\n")

    def findings(self, worker_id: str) -> list[Finding]:
        try:
            lines = self._found(worker_id).read_text(encoding="utf-8").split("\n")
        except FileNotFoundError:
            return []
        out = []
        for line in lines[:-1]:  # the last one has no end yet: still being written, or its writer was killed
            try:
                out.append(Finding.model_validate_json(line))
            except ValueError:
                pass  # half a line of a killed worker, with the next worker's first finding behind it
        return out

    def remove(self, worker_id: str) -> None:
        for path in (self._found(worker_id), self._state(worker_id)):
            path.unlink(missing_ok=True)

    def changed(self) -> Signal:
        return signal(self.folder)


class Several:
    """Every backend gets what is written; the first one answers."""

    def __init__(self, backends: list[AgentIpc]) -> None:
        self.backends, first = backends, backends[0]
        self.get, self.all, self.findings, self.changed = first.get, first.all, first.findings, first.changed

    def save(self, w: Worker) -> None:
        for b in self.backends:
            b.save(w)

    def add_finding(self, worker_id: str, finding: Finding) -> None:
        for b in self.backends:
            b.add_finding(worker_id, finding)

    def remove(self, worker_id: str) -> None:
        for b in self.backends:
            b.remove(worker_id)


# shortcut: the Chopper app's page and pool are woken by file changes under logs/agents/ (viewer/server.py); a backend that writes
# nowhere below it is seen only by their regular look
BACKENDS: dict[str, Callable[[], AgentIpc]] = {"file": lambda: FileIpc(LOGS_DIR / "agents")}


@cache
def ipc() -> AgentIpc:
    names = agent_settings().ipc
    if unknown := [n for n in names if n not in BACKENDS]:
        raise ValueError(f"CHOPPER_AGENT_IPC: unknown {unknown}, known: {sorted(BACKENDS)}")
    made = [BACKENDS[n]() for n in names]
    return made[0] if len(made) == 1 else Several(made)


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        a, b = FileIpc(Path(d) / "a"), FileIpc(Path(d) / "b")
        for x in (a, Several([b, FileIpc(Path(d) / "c")])):
            x.save(Worker(id="w1", title="t", task="x", requested_by=1))
            x.add_finding("w1", Finding(text="Preis: 12 €\nzweite Zeile"))
            assert x.get("w1").title == "t" and len(x.all()) == 1 and x.findings("w1")[0].text.endswith("zweite Zeile") and x.findings("w2") == []
        with open(a._found("w1"), "a", encoding="utf-8") as f:
            f.write('{"text": "half')
        assert len(a.findings("w1")) == 1, "a line still being written is not read"
        a.add_finding("w1", Finding(text="lost with it"))
        a.add_finding("w1", Finding(text="next"))
        assert [f.text for f in a.findings("w1")][-1] == "next"
        assert FileIpc(Path(d) / "c").findings("w1"), "the second backend was written too"
        a.remove("w1")
        assert a.get("w1") is None and a.findings("w1") == []
    print("agent ipc self-check PASS")
