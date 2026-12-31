"""Agent adapter boundary (B18): Chopper hosts an external agent as a conversation; the agent acts only via MCP tools."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from ..core import usertasks
from ..core.changes import Signal
from ..core.paths import DATA_DIR
from ..core.settings import agent_settings
from .usage import Usage


class AgentEvent(BaseModel):
    """One thing the hosted agent said or did, in the order it happened. Host-neutral."""
    n: int
    kind: Literal["user", "text", "tool_call", "tool_result", "done", "error", "notice"]
    text: str = ""
    tool: str | None = None
    ok: bool | None = None
    data: dict[str, Any] = {}
    at: float = 0.0  # when; 0 in logs from before 2026-12-31


class AgentAdapter(Protocol):
    """When its process dies by itself in the middle of a turn, the turn ends with an "error" event with data["crashed"]: that is all
    viewer/workers.py needs to let another agent go on from the findings, whichever AI it is."""
    id: str
    usage: Usage
    asking: bool  # paused at its budget with a message waiting for the user's answer

    def send(self, message: str) -> None: ...
    def charge(self, usd: float, what: str) -> None: ...
    def events(self, since: int) -> list[AgentEvent]: ...
    @property
    def busy(self) -> bool: ...
    def stop(self) -> None: ...


NEWS = Signal()  # some adapter has a new event, or began or ended a turn


class EventLog:
    """Thread-safe append-only event list shared by adapters; with a path (JSONL) it survives a Chopper app restart."""

    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._path = path
        if path:
            path.touch()  # an empty chat tab comes back too
        lines = path.read_text(encoding="utf-8").splitlines() if path else []
        self._events: list[AgentEvent] = [AgentEvent.model_validate_json(x) for x in lines if x.strip()]

    def add(self, kind: str, **fields: Any) -> None:
        with self._lock:
            event = AgentEvent(n=len(self._events), kind=kind, at=time.time(), **fields)
            self._events.append(event)
            if self._path:
                with self._path.open("a", encoding="utf-8") as f:
                    f.write(event.model_dump_json() + "\n")
        NEWS.bump()

    def since(self, n: int) -> list[AgentEvent]:
        with self._lock:
            return self._events[max(n, 0):]


class Metered:
    """Shared by the adapters: counts what each turn cost and holds messages while the budget waits for the user."""
    log: EventLog

    def _meter(self, label: str, budget: float) -> None:
        self.label = label
        self.usage = Usage(budget, self.log.since(0))
        self._gate = threading.RLock()
        self._held: list[str] = []
        self._task: str | None = None

    _busy = False

    @property
    def busy(self) -> bool:
        return self._busy

    @busy.setter
    def busy(self, value: bool) -> None:
        self._busy = value
        NEWS.bump()

    @property
    def asking(self) -> bool:
        return self._task is not None

    def _deliver(self, message: str) -> None:
        raise NotImplementedError

    def send(self, message: str) -> None:
        with self._gate:
            if not self.usage.paused:
                return self._deliver(message)
            self._held.append(message)
            self.log.add("notice", text=f"Paused at its budget. Waiting for your answer in Tasks for you: \"{message}\"")
            if self._task is None:
                self._ask()

    def _turn_done(self, ok: bool, text: str, turn_usd: float | None, data: dict[str, Any]) -> None:
        """The notice goes before the turn's end, which stays the last event of a turn."""
        with self._gate:
            if self.usage.add(turn_usd):
                self.log.add("notice", text=f"This agent has used {self.usage.describe()}."
                             + (" It is paused: the next message asks you first." if self.usage.paused else ""),
                             data=self.usage.view())
            self.log.add("done", ok=ok, text=text,
                         data={**data, "turn_usd": turn_usd, "used_usd": round(self.usage.spent, 4)})

    def charge(self, usd: float, what: str) -> None:
        """A background agent of this chat spent it: one budget for the whole job."""
        if usd <= 0:
            return
        with self._gate:
            self.usage.add(usd)
            self.log.add("notice", text=f"{what} used ${usd:.2f}. Together: "
                         + (self.usage.describe() if self.usage.budget else f"${self.usage.spent:.2f}") + ".",
                         data={**self.usage.view(), "charged": usd})

    def _ask(self) -> None:
        full = self.usage.level >= self.usage.pauses[-1]
        task = usertasks.create(
            "approve", f"agent:{os.getpid()}", f"{self.label} has used {self.usage.describe()}. Let it continue?",
            {"approve": self._continue, "reject": self._refuse},
            detail={"Approve": f"it goes on with a new ${self.usage.budget:.2f} budget" if full
                    else f"it goes on until {next(p for p in self.usage.pauses if p > self.usage.level)}%",
                    "Reject": "the waiting message is dropped and it stays paused"})
        self._task = task.id
        usertasks.update(task.id, seen=True)  # the user's business: never reported to the agent as one of its own tasks

    def _continue(self, task: usertasks.UserTask) -> dict[str, Any]:
        with self._gate:
            self.usage.approve()
            self.log.add("notice", text="You let it continue.", data={"continued": True})
            held, self._held, self._task = self._held, [], None
            try:
                self._deliver("\n\n".join(held))
            except OSError as exc:
                self.log.add("error", text=f"agent could not start: {exc}")
                raise
        return {"ok": True}

    def _refuse(self, task: usertasks.UserTask) -> dict[str, Any]:
        with self._gate:
            self.log.add("error", text="Not continued: you stopped it at its usage budget.")
            self._held, self._task = [], None
        return {"ok": True}

    def _drop_question(self) -> None:
        with self._gate:
            task, self._task, self._held = self._task, None, []
        if task:
            usertasks.cancel(task)


class StubAdapter(Metered):
    """Answers without a model: for probes and for running the UI with no agent configured."""
    id = "stub"

    def __init__(self, system_extra: str = "", env: dict[str, str] | None = None, store: Path | None = None,
                 label: str = "The agent", budget: float = 0.0) -> None:
        self.log = EventLog(store)
        self._meter(label, budget)
        self.busy = False
        self._stopped = threading.Event()

    def _deliver(self, message: str) -> None:
        self.log.add("user", text=message)
        self.busy = True
        delay = agent_settings().stub_delay_s

        def reply():
            if delay and self._stopped.wait(delay):
                return
            self.log.add("text", text=f"stub agent received: {message}")
            self._turn_done(True, "", agent_settings().stub_cost_usd, {})
            self.busy = False
        threading.Thread(target=reply, daemon=True).start() if delay else reply()

    def events(self, since: int) -> list[AgentEvent]:
        return self.log.since(since)

    def stop(self) -> None:
        self._drop_question()
        self._stopped.set()
        self.busy = False


def known_terms_file() -> Path:
    return Path(agent_settings().known_terms_file or DATA_DIR / "agent" / "known_terms.txt")


def remember_user_text(message: str) -> None:
    """The user's chat line is already in the model's context, so redaction need not mask it (core/redaction known terms)."""
    path = known_terms_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(" ".join(message.split()) + "\n")


def make_adapter(system_extra: str = "", env: dict[str, str] | None = None, fresh_chat: bool = True,
                 store: Path | None = None, label: str = "The chat agent", ai: str = "",
                 fast: bool = False, budget: float | None = None) -> AgentAdapter:
    """ai: which one, "" = the configured default. The main chat agent (fresh_chat) or a background worker (its own prompt and environment). store: a chat's
    transcript file, kept across restarts (with the CLI's session id next to it, so the conversation resumes). fast: think less
    (the default agent CLI only)."""
    if fresh_chat:
        known_terms_file().unlink(missing_ok=True)  # a new chat: the previous conversation's words are not in this context
    if budget is None:
        budget = agent_settings().chat_budget_usd if store else agent_settings().worker_budget_usd  # workers keep no transcript
    from .catalog import CATALOG, DEFAULT, start_with
    default = start_with()
    ai = CATALOG.get(ai) or (CATALOG.get(default) if ai != DEFAULT else None)
    if ai:
        from .acp_agent import AcpAdapter
        return AcpAdapter(ai, system_extra, env, store, label, budget)
    if default == "stub":
        return StubAdapter(system_extra, env, store, label, budget)
    from .cli_agent import CliAgentAdapter
    return CliAgentAdapter(system_extra, env, store, label, budget, fast)
