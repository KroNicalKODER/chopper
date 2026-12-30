"""The Chopper app's pool of background worker agents (core/workers.py): starts queued workers up to
AgentSettings.max_workers, follows each one's events, notices when it is done or waits for the user, stops it on request.
Each worker is a hosted agent (agent/) with its own agent process and Chopper MCP server.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

import psutil

from ..agent import AgentAdapter, AgentEvent, make_adapter
from ..core import usertasks, workers
from ..core.changes import Signal, when_ended
from ..core.settings import agent_settings, tasks_settings
from ..surfaces.browser import surface

WORKER_PROMPT = ("You are a background worker agent started by the main agent; the user watches you in the "
                 "Chopper app's Agents panel and can stop you. Do only the task in the first message. Your browser windows, "
                 "desktops and tasks are your own. Guardrails apply: a submit waits for the user's approval; keep "
                 "going with anything else, and when only waiting is left, end your turn: you are told when the user "
                 "finishes. Never start workers. Call save_finding after every finished piece, one call each, with "
                 "everything the main agent needs of it. End with a short summary of the outcome (done, skipped and why, or "
                 "what the user still has to do).")


GO_ON = ("\n\nAnother agent worked on this task and its process died. Call read_findings first: those parts are done, do not do them "
         "again, go on with the rest. Its windows are not yours. If something may have been sent already, look it up on the site "
         "before you ask to send it; if you cannot tell, leave it and say so.")


def adapter_pids(ad: AgentAdapter, unknown: set[int] | None = None) -> set[int] | None:
    """The agent's CLI and the MCP server it started; `unknown` when there is no process (stub)."""
    proc = getattr(ad, "_proc", None)
    if proc is None or proc.poll() is not None:
        return unknown
    try:
        root = psutil.Process(proc.pid)
        return {root.pid, *(p.pid for p in root.children(recursive=True))}
    except psutil.Error:
        return set()


def _said(events: list[AgentEvent]) -> str:
    """What it said at the end of every turn. The last turn alone is not its result: an answer of the user that comes after
    the work was done wakes it once more, and it then says only "that is all" (2026-12-30: ten prices were lost that way)."""
    out, text = [], ""
    for e in events:
        if e.kind == "text":
            text = e.text
        elif e.kind in ("done", "error"):
            if (end := (e.text or text).strip()) and end not in out:
                out.append(end)
            text = ""
    return "\n\n".join(out)


class Pool:
    def __init__(self) -> None:
        self.live: dict[str, AgentAdapter] = {}
        self.parent: Callable[[int], AgentAdapter | None] = lambda pid: None  # the chat that asked for a worker (viewer/server.py)
        self.lock = threading.Lock()
        self.changed = Signal()  # a worker or task file changed, or an agent said something

    def adapters(self) -> dict[str, AgentAdapter]:
        with self.lock:
            return dict(self.live)

    def _start(self, w: workers.Worker) -> None:
        try:
            surface.ensure_shared()  # the Chopper app owns the shared browser, so no worker's exit closes others' windows
        except Exception:
            pass  # the worker's own server launches it then
        parent, budget = self.parent(w.requested_by), None
        if parent is not None and (left := parent.usage.left) is not None:
            cfg = agent_settings()
            held = sum(a.usage.left or 0.0 for a in self.adapters().values())  # shortcut: counts other chats' workers too
            budget = min(max(left - held, 0.0) / (cfg.max_workers + 1), cfg.worker_budget_usd or left)  # an equal share, one stays with the chat
            if budget < cfg.worker_min_usd:
                return self._end(w, "failed", "not started: too little is left of this job's budget. Do this part yourself.")
        ad = make_adapter(WORKER_PROMPT, env={workers.ROLE_ENV: "worker", workers.ID_ENV: w.id},
                          fresh_chat=False, label=f"Background agent \"{w.title}\"", ai=w.ai, budget=budget)
        with self.lock:
            self.live[w.id] = ad
        workers.save(w.model_copy(update={"state": "running", "step": "starting"}))
        try:
            ad.send(f"Task ({w.title}):\n{w.task}" + (GO_ON if w.restarts else ""))
        except OSError as exc:
            self._end(w, "failed", f"could not start: {exc}")

    def _end(self, w: workers.Worker, state: str, result: str = "", **more: Any) -> None:
        with self.lock:
            ad = self.live.pop(w.id, None)
        if ad is not None:
            threading.Thread(target=ad.stop, daemon=True).start()  # stdin closed: its server cleans up its windows
        workers.save(w.model_copy(update={"state": state, "result": result or w.result, "step": "", **more}))
        if ad is not None and (parent := self.parent(w.requested_by)):  # last: whatever it does, the worker's end is written
            parent.charge(ad.usage.spent, f'Background agent "{w.title}"')

    def _crashed(self, w: workers.Worker, why: str) -> None:
        """Its process is gone, its findings are not: another agent goes on from them. One that was finished or stopped never comes here."""
        if w.restarts < agent_settings().worker_restarts and usertasks.owner_alive(w.requested_by, w.created):
            self._end(w, "queued", restarts=w.restarts + 1)
        else:
            self._end(w, "failed", why)

    def tick(self) -> None:
        running = len(self.adapters())
        for w in workers.all_workers():
            if w.state in workers.FINAL:
                continue
            ad = self.adapters().get(w.id)
            if w.stop_requested:
                self._end(w, "stopped", "stopped by the user" if ad else "stopped before it started")
                continue
            if w.state == "queued":
                when_ended(w.requested_by, self.changed.bump)
                if not usertasks.owner_alive(w.requested_by, w.created):
                    self._end(w, "stopped", "the agent that asked for it has ended")
                elif running < agent_settings().max_workers:
                    self._start(w)
                    running += 1
                continue
            if ad is None:
                self._crashed(w, "the Chopper app restarted while it ran")
                continue
            used = ad.usage.view()
            if w.usage != used:
                w = workers.save(w.model_copy(update={"usage": used}))
            if ad.asking:
                if w.state != "waiting_user":
                    workers.save(w.model_copy(update={"state": "waiting_user", "step": "paused at its budget"}))
                continue
            events = ad.events(0)
            last_tool = next((e.tool for e in reversed(events) if e.kind == "tool_call"), "")
            last_text = next((e.text for e in reversed(events) if e.kind == "text" and e.text), "")
            if ad.busy or not events or events[-1].kind not in ("done", "error"):
                step = last_tool or last_text[:80]
                if w.state != "running" or w.step != step:
                    workers.save(w.model_copy(update={"state": "running", "step": step}))
                continue
            if events[-1].data.get("crashed"):
                self._crashed(w, events[-1].text)
                continue
            pids = adapter_pids(ad, unknown=set())
            mine = [t for t in usertasks.all_tasks() if t.pid in pids]
            if any(t.state not in usertasks.FINAL for t in mine) or any(not t.seen for t in mine):
                if w.state != "waiting_user":
                    workers.save(w.model_copy(update={"state": "waiting_user", "step": "waiting for you"}))
                continue
            failed = events[-1].kind == "error"
            self._end(w, "failed" if failed else "done", _said(events) or last_text)

    def stop_all(self) -> None:
        for w in workers.all_workers():
            if w.state not in workers.FINAL:
                workers.save(w.model_copy(update={"stop_requested": True}))

    def run(self) -> None:
        try:
            workers.clear_old()
        except Exception:
            pass  # tried again at the next start
        while True:
            seen = self.changed.n
            try:
                self.tick()
            except Exception:
                pass  # a bad file must not stop the pool
            self.changed.wait(seen, tasks_settings().recheck_s)  # files, and every step of a running worker (agent.NEWS)

    def shutdown(self) -> None:
        for wid, ad in self.adapters().items():
            ad.stop()
            w = workers.get(wid)
            if w and w.state not in workers.FINAL:
                workers.save(w.model_copy(update={"state": "stopped", "result": "the Chopper app closed"}))


POOL = Pool()
