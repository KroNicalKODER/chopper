"""What a hosted agent worked on, for the run board: one row per request of the user, folded from the event log like usage.py."""
from __future__ import annotations

from typing import Any, Sequence

from pydantic import BaseModel

GO_ON = "Go on where you stopped."  # a turn cut at its budget, taken up again: still the same job
TASK_NOTE = "The user finished these tasks:"  # Chopper's own note to the agent, not a new request


class Job(BaseModel):
    title: str
    state: str = "running"  # running, waiting (at its budget), completed, failed, cancelled
    started: float = 0.0  # 0 = not known (written before events had a time)
    ended: float = 0.0
    calls: int = 0  # how often the AI was asked: each of its replies, whatever number of tools it used in it
    tools: int = 0
    usd: float | None = None  # known when a turn ends; None = not reported (yet)


def fold(events: Sequence[Any], busy: bool, asking: bool = False) -> list[Job]:
    jobs: list[Job] = []
    asked = True  # the next thing the agent says or does is a new reply
    for e in events:
        if e.kind == "user" and (not jobs or not e.text.startswith((TASK_NOTE, GO_ON))):
            jobs.append(Job(title=" ".join(e.text.split())[:200], started=e.at))
        if not jobs:
            continue
        job = jobs[-1]
        if e.kind == "user":
            asked, job.state = True, "running"
        elif e.kind in ("text", "tool_call"):
            job.calls += asked
            job.tools += e.kind == "tool_call"
            asked = False
        elif e.kind == "tool_result":
            asked = True
        elif e.kind in ("done", "error"):
            asked, job.ended = True, e.at
            job.state = "completed" if e.kind == "done" and e.ok is not False else "failed"
            if (usd := e.data.get("turn_usd")) is not None:
                job.usd = round((job.usd or 0.0) + usd, 4)
    for job in jobs[:-1] if busy else jobs:
        if job.state == "running":
            job.state = "cancelled"  # stopped, or the app was closed
    if jobs and busy:
        jobs[-1].state, jobs[-1].ended = "running", 0.0
    elif jobs and asking:
        jobs[-1].state = "waiting"
    return jobs


if __name__ == "__main__":
    from . import AgentEvent

    def log(*items: tuple[str, dict[str, Any]]) -> list[AgentEvent]:
        return [AgentEvent(n=i, kind=k, **v) for i, (k, v) in enumerate(items)]
    call, back, end = ("tool_call", {"tool": "x"}), ("tool_result", {"ok": True}), ("done", {"ok": True, "data": {"turn_usd": .1}})
    first = [("user", {"text": "compare"}), ("text", {"text": "ok"}), call, call, back, back, call, back, ("text", {"text": "here"}), end]
    a, = fold(log(*first), busy=False)
    assert (a.calls, a.tools, a.usd, a.state) == (3, 3, .1, "completed"), a
    a, = fold(log(*first, ("user", {"text": TASK_NOTE}), ("text", {"text": "thanks"}), end), busy=False)
    assert (a.calls, a.usd) == (4, .2), "a note of Chopper's goes on with the same job"
    a, b = fold(log(*first, ("user", {"text": "more"}), call), busy=True)
    assert (a.state, b.state, b.calls, b.usd) == ("completed", "running", 1, None)
    assert fold(log(("user", {"text": "x"}), call), busy=False)[0].state == "cancelled" and fold([], False) == []
    print("jobs self-check PASS")
