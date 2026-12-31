"""Chop tools: record successful tool calls, replay them without model calls, roll back."""
from __future__ import annotations

import functools
import os
import threading
import uuid
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import inspect
from typing import Any, Callable

from pydantic import BaseModel

from ..core import clips, usertasks
from ..core.errors import ChopperError, Code
from ..core.redaction import get_redactor
from ..core.redaction.boundary import redact_result
from ..core.result import err, err_from, ok
from ..core.settings import agent_settings, replay_settings
from ..db.store import SqliteChopStore
from ..surfaces.browser import surface
from ..surfaces.browser.surface import close_done, page_state
from ..surfaces.desktop import sessions
from ..trajectory import cards, contract, offer
from ..trajectory import repair as repairs
from ..trajectory import replay as replayer
from ..trajectory.record import JOB, RECORDER, observe
from .tools_discovery import state_hash

TOOLS: dict[str, Callable[..., dict[str, Any]]] = {}


class ReplayItem(BaseModel):
    slug: str
    params: dict[str, str] | None = None


def run_many(runs: list[ReplayItem], stopped: Callable[[], bool] = lambda: False, agent: str | None = None) -> list[dict[str, Any]]:
    """Every run's result in order, at most max_parallel working at once; those that wait for the user let the next begin.
    stopped: runs that have not begun do not begin. agent: who started them; None = a person."""
    cfg = replay_settings()
    places = threading.Semaphore(cfg.max_parallel)
    batch = f"batch_{uuid.uuid4().hex[:8]}"  # approvals of these runs show as one group

    def one(r: ReplayItem) -> dict[str, Any]:
        with _turn(r.slug), replayer.place(places):  # in this order: one that waits for its turn takes no place
            if stopped():
                return err(Code.REPLAY, "stopped before it began")
            usertasks.set_batch(batch)
            try:
                return replayer.replay(r.slug, _store(), TOOLS, params=r.params, agent=agent)
            finally:
                usertasks.set_batch(None)
    with ThreadPoolExecutor(max_workers=min(len(runs), max(cfg.max_parallel, cfg.max_waiting)), thread_name_prefix="chopper-replay") as pool:
        results = list(pool.map(one, runs))
    return [{"slug": r.slug, "ok": res["ok"], "run_id": res.get("run_id") or (res.get("data") or {}).get("run_id")
             or ((res.get("error") or {}).get("details") or {}).get("run_id"),
             "state": (res.get("data") or {}).get("state"), "copied": (res.get("data") or {}).get("copied"), "error": res.get("error")}
            for r, res in zip(runs, results)]


_TURNS: dict[str, threading.Lock] = {}


@contextmanager
def _turn(slug: str):
    """A Chop that is not proven beside other runs of itself runs alone. shortcut: within this process only."""
    if not _alone(slug):
        yield
        return
    with _TURNS.setdefault(slug, threading.Lock()):
        if _alone(slug):  # the runs before this one may have proven it
            yield
            return
    yield


def _alone(slug: str) -> str | None:
    view = _store().latest_verified(slug)
    return contract.one_at_a_time(view) if view else None


class Recording:
    """Wraps server.tool so every tool is reachable by name (replay) and observed (record)."""

    def __init__(self, server) -> None:
        self._server = server

    def tool(self, **kw: Any):
        register = self._server.tool(**kw)

        def wrap(fn):
            name = kw.get("name") or fn.__name__
            TOOLS[name] = fn
            sig = inspect.signature(fn)

            @functools.wraps(fn)
            def observed(*a: Any, **k: Any) -> dict[str, Any]:
                try:
                    get_redactor()  # before anything runs: without the privacy model no result could be returned
                except ChopperError as exc:  # raised further on, the MCP library would hide the reason from the agent
                    return err_from(exc)
                replayer.expire(_store())
                args = {n: v.model_dump() if isinstance(v, BaseModel) else v
                        for n, v in sig.bind(*a, **k).arguments.items()}
                _learn(args)  # before the call: its own result already shows these words unmasked
                result = fn(*a, **k)
                if isinstance(result, dict):  # a picture is a look, not a step
                    observe(name, args, result)
                told = result if isinstance(result, dict) else result[0] if isinstance(result, list) and result else None
                if isinstance(told, dict) and (news := usertasks.news()):  # the agent may never ask how its question ended
                    told["user_answered"] = redact_result(ok({"tasks": [usertasks.view(t) for t in news]}))["data"]["tasks"]
                return result

            return register(observed)

        return wrap


def _learn(value: Any) -> None:
    """Every string the agent sent is already known to the model (redaction known terms)."""
    if isinstance(value, str):
        get_redactor().learn(value)
    elif isinstance(value, dict):
        for v in value.values():
            _learn(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _learn(v)


_STORE_LOCK = threading.Lock()  # Alembic's upgrade on first open is not thread-safe; tool calls can arrive together


@functools.cache
def _open_store() -> SqliteChopStore:
    store = SqliteChopStore()
    store.fail_orphaned_runs()
    return store


def _store() -> SqliteChopStore:
    with _STORE_LOCK:
        return _open_store()


def register(server) -> None:
    TOOLS["state_hash"], TOOLS["page_state"], TOOLS["close_done"] = state_hash, page_state, close_done  # internal, for replay; not MCP tools
    @server.tool(
        name="record_start",
        description=(
            "Start recording a Chop (a replayable automation). From now on every SUCCESSFUL action tool "
            "call (desktop, browser, terminal) becomes a step; failed attempts and searches are not steps. "
            "Find elements with find_elements before acting so Chopper can re-find them on replay. slug is "
            "a short id like 'notepad-hello'; recording an existing slug adds a new version. params maps a "
            "param name to the example value you will use while recording (e.g. {\"prompt\": \"What is 2+2?\"}): "
            "every tool argument equal to that whole value is saved as the param (also a button, tab or box with exactly that "
            "name: another value presses another one), and replay(params=...) "
            "supplies a new value. Never put vault values or credentials in params. directions: what a later run "
            "should know (popups, what it does not do), in the user's words when they gave any."
        ),
    )
    def record_start(slug: str, title: str, params: dict[str, str] | None = None,
                     directions: str = "") -> dict[str, Any]:
        if len(directions) > replay_settings().directions_max_chars:
            return err(Code.POLICY, "directions are too long", {"max_chars": replay_settings().directions_max_chars})
        try:
            RECORDER.start(slug.strip(), title.strip(), params, directions)
        except ValueError as exc:
            return err(Code.POLICY, str(exc))
        return ok({"recording": slug})

    @server.tool(name="record_stop", description="Stop recording and save the steps as the Chop's newest verified version.")
    def record_stop() -> dict[str, Any]:
        try:
            return ok(RECORDER.stop(_store()))
        except ValueError as exc:
            return err(Code.POLICY, str(exc))

    @server.tool(name="record_cancel", description="Stop recording and discard the steps.")
    def record_cancel() -> dict[str, Any]:
        return ok({"discarded_steps": RECORDER.cancel()})

    @server.tool(
        name="job_steps",
        description="The steps of the job you are doing (everything since the last finish_job), one line each with its key. "
                    "Read it before finish_job(save_as=...) to see what a Chop would repeat and which detours to leave out.",
    )
    def job_steps() -> dict[str, Any]:
        return ok(JOB.job())

    @server.tool(
        name="finish_job",
        description=(
            "Call this once, last, when the user's whole job is done. It ends your desktop sessions and browser windows (do not "
            "end them one by one first) and the Chopper app asks the user whether to close them. Decide whether the job is worth "
            "repeating: if the user will likely want it again and it is a fixed series of steps, pass save_as (a short id like "
            "'weekly-report') and title, and the user is asked to save it as a Chop. Otherwise leave save_as empty: a "
            "one-off, or a job where you had to judge what you saw at each step, is not a Chop. params maps an input's name "
            "to the example value you used (a whole argument), so the next run can take another one. leave_out: keys from "
            "job_steps of detours and wrong turns. directions: what a later run should know. Nothing is saved without "
            "the user's click; do not wait for it. Find elements with find_elements before acting, or the steps "
            "cannot be repeated."
        ),
    )
    def finish_job(save_as: str = "", title: str = "", directions: str = "", params: dict[str, str] | None = None,
                   leave_out: list[str] | None = None) -> dict[str, Any]:
        if RECORDER.active:
            return err(Code.POLICY, "stop or cancel the recording first")
        if replayer.RUNNING:
            return err(Code.POLICY, "a replay is still running")
        try:
            task = offer.ask(_store(), save_as.strip(), title, directions, params, leave_out) if save_as.strip() else None
        except ValueError as exc:
            return err(Code.POLICY, str(exc) + ". Nothing was ended; correct it and call finish_job again")
        for run_id in list(replayer.HELD):
            replayer.release(_store(), run_id)
        ended = sessions.end_all_sessions()
        screens = [f"desktop:{d}" for d in sessions.HANDED] + [f"browser:{k}" for k in surface.finish_job()]
        sessions.HANDED.clear()
        JOB.forget()
        clips.end_job()
        if screens:
            for t in usertasks.open_tasks():  # still not answered for the last job: one question for both
                if t.kind == "close_windows" and t.pid == os.getpid():
                    screens = [s for s in t.detail["screens"] if s not in screens] + screens
                    usertasks.cancel(t.id)
            usertasks.create("close_windows", f"agent:{os.getpid()}", "close the windows it used?", {},
                             detail={"screens": screens})
        return ok({"ended_sessions": len(ended), "windows_left_to_the_user": len(screens),
                   "asked_to_save": task is not None and save_as.strip(), "next": "nothing to wait for: tell the user the result"})

    @server.tool(
        name="replay",
        description=(
            "Replay the latest verified version of a Chop deterministically, with no model calls. Each step "
            "re-finds its window and element, runs the same tool and re-checks its postcondition; the run "
            "stops safely at the first failure and returns a failure bundle path. A step that needed the user's "
            "approval when recorded waits for it again (an approve task in the Chopper app) and the run stops "
            "safely if the user rejects it. Sessions and the browser the run opened are "
            "cleaned up; after a failure they stay open for held_for_repair_s so repair_apply can continue the "
            "run from the failed step. Starting another replay ends a held run. A Chop recorded with params "
            "needs every one of them in params (a refusal lists them). window: run it in that browser window and leave "
            "it open for you or the next Chop; if the window is already on the Chop's site, its first page load is "
            "skipped, so it goes on where the page is (the next question in the same chat). What it copied is in "
            "data.copied and usable as {{copied:<name>}}; the next run overwrites the same name."
        ),
    )
    def replay(slug: str, params: dict[str, str] | None = None, window: str | None = None) -> dict[str, Any]:
        if RECORDER.active:
            return err(Code.POLICY, "stop or cancel the recording before replaying")
        with _turn(slug):
            return replayer.replay(slug, _store(), TOOLS, params=params, window=window, agent=agent_settings().id)

    @server.tool(
        name="replay_many",
        description=(
            "Replay several Chops at once, each on its own hidden desktop: runs = [{\"slug\": ..., \"params\": {...}}]. "
            "The same slug may appear several times with different params (bulk data entry). Each run is an "
            "ordinary replay (own run_id, failure bundle, repair hold); returns every run's result in order and "
            "the wall time. Browser Chops each get their own browser windows, so they run in parallel too. Steps "
            "that need approval wait for the user, shown as one group per step."
        ),
    )
    def replay_many(runs: list[ReplayItem]) -> dict[str, Any]:
        if RECORDER.active:
            return err(Code.POLICY, "stop or cancel the recording before replaying")
        if not runs:
            return err(Code.POLICY, "runs must list at least one {slug, params}")
        started = time.perf_counter()
        out = run_many(runs, agent=agent_settings().id)
        alone = {s: why for s in {r.slug for r in runs} if (why := _alone(s))}
        return ok({"runs": out, "all_ok": all(r["ok"] for r in out), **({"one_at_a_time": alone} if alone else {}),
                   "wall_s": round(time.perf_counter() - started, 2)})

    @server.tool(
        name="cancel_replay",
        description=("Stop a running replay before its next step and clean up (run_id from replay or replay_many; "
                     "omit it to stop every running replay). For a failed run held for repair, drops the hold and "
                     "ends its sessions."),
    )
    def cancel_replay(run_id: str | None = None) -> dict[str, Any]:
        return replayer.cancel(_store(), run_id)

    @server.tool(name="list_chops", 
                 description="List the saved Chops. card says what each one does, the user's directions, the inputs it "
                 "needs, what it copies, where it starts, whether it may send something and whether it can run in a "
                 "window you name. Use a Chop only for a part of the task its card really covers; none fitting is fine.")
    def list_chops() -> dict[str, Any]:
        store, out = _store(), []
        for c in store.list_chops():
            view = store.latest_verified(c["slug"])
            directions = c.pop("directions")
            out.append({**c, "card": cards.card(view, c["title"], directions) if view else None})
        return ok({"chops": out, "recording": RECORDER.active and RECORDER.active["slug"]})

    @server.tool(
        name="rollback_chop",
        description="Retire a Chop's latest verified version so the previous verified version is used again.",
    )
    def rollback_chop(slug: str) -> dict[str, Any]:
        try:
            current = _store().rollback(slug)
        except ValueError as exc:
            return err(Code.NOT_FOUND, str(exc))
        return ok({"slug": slug, "now_using_version": current.version if current else None})

    @server.tool(
        name="repair_request",
        description=(
            "After a replay failed, get the repair request for its run_id: the failed step and error (with "
            "candidate elements), the failure bundle (tree size, elements near the last good one, screenshot "
            "path), every step of the version in marker form, and the rules a proposal must follow."
        ),
    )
    def repair_request(run_id: str) -> dict[str, Any]:
        request = repairs.build_request(run_id, _store())
        if request is None:
            return err(Code.NOT_FOUND, f"run {run_id!r} has no failed step to repair")
        return ok(request.model_dump(), run_id=run_id)

    @server.tool(
        name="repair_apply",
        description=(
            "Apply a repair proposal to the version that failed in run_id. Chopper rejects proposals that add "
            "surfaces, approvals or approval-gated commands, builds a draft version, replays it, and makes it "
            "the current verified version only if every step passes. user_approved=true only after the USER "
            "agreed to the side effects listed by a previous refusal."
        ),
    )
    def repair_apply(run_id: str, proposal: repairs.RepairProposal, user_approved: bool = False) -> dict[str, Any]:
        if RECORDER.active:
            return err(Code.POLICY, "stop or cancel the recording before repairing")
        return repairs.apply(run_id, proposal, _store(), TOOLS, agent_settings().id, user_approved)
