"""Engine-to-DB contract for Chops. One short transaction per call (DB.md D8)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

import psutil
from sqlalchemy import event, func, select
from sqlalchemy.orm import aliased

from ..core.paths import CHOPPER_DB, DB_CHANGED
from .engine import make_engine, make_sessionmaker, upgrade
from .models import AgentAssist, AuditEvent, Chop, ChopVersion, Repair, Run, Step, StepResult, utc_now

TERMINAL_STATES = frozenset({"failed", "cancelled", "completed"})


@dataclass(frozen=True)
class StepSpec:
    step_key: str
    surface: str
    action: str
    target: dict[str, Any]
    inputs: dict[str, Any]  # $vault / $param refs only (D11, D13)
    idempotent: bool
    preconditions: dict[str, Any] | None = None
    postconditions: dict[str, Any] | None = None


@dataclass(frozen=True)
class VersionView:
    chop_id: str
    version_id: str
    version: int
    status: str
    steps: list[StepSpec] = field(default_factory=list)
    step_ids: list[str] = field(default_factory=list)
    side_by_side: bool = False  # its commands were proven to give the same results beside another run


def _python_alive(pid: int) -> bool:
    # shortcut: "alive" = the pid is still a python process; a reused pid keeps a dead run waiting
    try:
        return psutil.Process(pid).name().lower().startswith("python")
    except psutil.Error:
        return False


class ChopStore(Protocol):
    def create_chop(self, slug: str, title: str) -> str: ...
    def add_version(self, chop_id: str, steps: list[StepSpec], created_by: str,
                    parent_id: str | None = None) -> str: ...
    def set_version_status(self, version_id: str, status: str) -> None: ...
    def set_side_by_side(self, version_id: str) -> None: ...
    def latest_verified(self, slug: str) -> VersionView | None: ...
    def version(self, version_id: str) -> VersionView: ...
    def failure(self, run_id: str) -> dict[str, Any] | None: ...
    def chop_id(self, slug: str) -> str | None: ...
    def directions(self, slug: str) -> str | None: ...
    def set_directions(self, slug: str, text: str) -> None: ...
    def list_chops(self) -> list[dict[str, Any]]: ...
    def recent_runs(self, limit: int) -> list[dict[str, Any]]: ...
    def rollback(self, slug: str) -> VersionView | None: ...
    def start_run(self, version_id: str, agent: str | None = None,
                  params: dict[str, Any] | None = None) -> str: ...
    def set_run_state(self, run_id: str, state: str) -> None: ...
    def fail_orphaned_runs(self, alive: Callable[[int], bool] | None = None) -> int: ...
    def record_step_result(self, run_id: str, step_id: str, outcome: str, duration_ms: int | None = None,
                           error: dict[str, Any] | None = None, evidence: list[str] | None = None) -> str: ...
    def uncertain(self, slug: str) -> list[dict[str, Any]]: ...
    def clear_uncertain(self, result_ids: list[str], note: str) -> None: ...
    def record_assist(self, run_id: str, agent: str, kind: str, request: dict[str, Any],
                      response: dict[str, Any] | None = None, step_result_id: str | None = None) -> str: ...
    def propose_repair(self, step_result_id: str, from_version_id: str, diff: dict[str, Any],
                       proposed_by: str, assist_id: str | None = None) -> str: ...
    def accept_repair(self, repair_id: str, to_version_id: str) -> None: ...
    def audit(self, kind: str, detail: dict[str, Any], run_id: str | None = None) -> str: ...


def _tell(_session: Any) -> None:
    try:
        DB_CHANGED.touch()
    except OSError:
        pass  # the app's own look finds it


class SqliteChopStore:
    def __init__(self, path: Path = CHOPPER_DB, migrate: bool = True) -> None:
        if migrate:
            upgrade("chop", path)
        self._engine = make_engine(path)
        self._session = make_sessionmaker(self._engine)
        event.listen(self._session, "after_commit", _tell)

    def close(self) -> None:
        self._engine.dispose()

    def _add(self, row: Any) -> str:
        with self._session.begin() as s:
            s.add(row)
            s.flush()
            return row.id

    def create_chop(self, slug: str, title: str) -> str:
        return self._add(Chop(slug=slug, title=title))

    def add_version(self, chop_id: str, steps: list[StepSpec], created_by: str,
                    parent_id: str | None = None) -> str:
        if len({s.step_key for s in steps}) != len(steps):
            raise ValueError("duplicate step_key in version")
        with self._session.begin() as s:
            last = s.scalar(select(func.max(ChopVersion.version)).where(ChopVersion.chop_id == chop_id))
            ver = ChopVersion(chop_id=chop_id, version=(last or 0) + 1, parent_id=parent_id, created_by=created_by)
            s.add(ver)
            s.flush()
            s.add_all(Step(chop_version_id=ver.id, ordinal=i, **vars(spec)) for i, spec in enumerate(steps))
            return ver.id

    def set_version_status(self, version_id: str, status: str) -> None:
        with self._session.begin() as s:
            s.get_one(ChopVersion, version_id).status = status

    def set_side_by_side(self, version_id: str) -> None:
        with self._session.begin() as s:
            s.get_one(ChopVersion, version_id).side_by_side = 1

    def latest_verified(self, slug: str) -> VersionView | None:
        with self._session() as s:
            ver = s.scalar(
                select(ChopVersion).join(Chop).where(Chop.slug == slug, ChopVersion.status == "verified")
                .order_by(ChopVersion.version.desc()).limit(1))
            return None if ver is None else self._view(s, ver)

    def version(self, version_id: str) -> VersionView:
        with self._session() as s:
            return self._view(s, s.get_one(ChopVersion, version_id))

    @staticmethod
    def _view(s: Any, ver: ChopVersion) -> VersionView:
        rows = s.scalars(select(Step).where(Step.chop_version_id == ver.id).order_by(Step.ordinal)).all()
        specs = [StepSpec(r.step_key, r.surface, r.action, r.target, r.inputs, r.idempotent,
                          r.preconditions, r.postconditions) for r in rows]
        return VersionView(ver.chop_id, ver.id, ver.version, ver.status, specs, [r.id for r in rows], bool(ver.side_by_side))

    def failure(self, run_id: str) -> dict[str, Any] | None:
        """The failed step of a run, with its version and Chop, or None if no step failed."""
        with self._session() as s:
            row = s.execute(
                select(StepResult, Step.step_key, ChopVersion.id, ChopVersion.version, Chop.slug, Run.params)
                .join(Step, StepResult.step_id == Step.id).join(ChopVersion, Step.chop_version_id == ChopVersion.id)
                .join(Chop).join(Run, StepResult.run_id == Run.id)
                .where(StepResult.run_id == run_id, StepResult.outcome == "failed")).first()
        if row is None:
            return None
        res, step_key, version_id, version, slug, params = row
        return {"step_result_id": res.id, "step_key": step_key, "version_id": version_id, "version": version,
                "chop": slug, "error": res.error, "evidence": res.evidence or [], "params": params}

    def chop_id(self, slug: str) -> str | None:
        with self._session() as s:
            return s.scalar(select(Chop.id).where(Chop.slug == slug))

    def directions(self, slug: str) -> str | None:
        with self._session() as s:
            return s.scalar(select(Chop.directions).where(Chop.slug == slug))

    def set_directions(self, slug: str, text: str) -> None:
        with self._session.begin() as s:
            chop = s.scalar(select(Chop).where(Chop.slug == slug))
            if chop is None:
                raise ValueError(f"no Chop {slug!r}")
            chop.directions = text.strip() or None

    def list_chops(self) -> list[dict[str, Any]]:
        with self._session() as s:
            parent = aliased(ChopVersion)
            rows = s.execute(select(Chop.slug, Chop.title, Chop.directions, ChopVersion.version, ChopVersion.status,
                                    ChopVersion.created_by, parent.version)
                             .join(ChopVersion, ChopVersion.chop_id == Chop.id)
                             .outerjoin(parent, ChopVersion.parent_id == parent.id)
                             .order_by(Chop.slug, ChopVersion.version)).all()
        out: dict[str, dict[str, Any]] = {}
        for slug, title, directions, version, status, created_by, parent_version in rows:
            out.setdefault(slug, {"slug": slug, "title": title, "directions": directions, "versions": []})["versions"].append(
                {"version": version, "status": status, "created_by": created_by, "parent": parent_version})
        return list(out.values())

    def recent_runs(self, limit: int) -> list[dict[str, Any]]:
        """Newest runs first, each with every step of its version and this run's outcome per step (None = not yet)."""
        with self._session() as s:
            runs = s.execute(select(Run, ChopVersion.version, Chop.slug)
                             .join(ChopVersion, Run.chop_version_id == ChopVersion.id)
                             .join(Chop, ChopVersion.chop_id == Chop.id)
                             .where(Run.started_at.is_not(None))
                             .order_by(Run.started_at.desc()).limit(limit)).all()
            out = []
            for run, version, slug in runs:
                results = {r.step_id: r for r in s.scalars(select(StepResult).where(StepResult.run_id == run.id))}
                steps = s.scalars(select(Step).where(Step.chop_version_id == run.chop_version_id)
                                  .order_by(Step.ordinal)).all()
                ai_calls = s.scalar(select(func.count()).select_from(AgentAssist).where(AgentAssist.run_id == run.id))
                out.append({"run_id": run.id, "chop": slug, "version": version, "state": run.state,
                            "agent": run.agent, "started_at": run.started_at, "ended_at": run.ended_at,
                            "ai_calls": ai_calls,
                            "steps": [{"step_key": st.step_key, "action": st.action, "surface": st.surface,
                                       "outcome": results[st.id].outcome if st.id in results  # started = not yet
                                       and results[st.id].outcome != "started" else None,
                                       "duration_ms": results[st.id].duration_ms if st.id in results else None}
                                      for st in steps]})
        return out

    def rollback(self, slug: str) -> VersionView | None:
        """Retire the latest verified version; the previous verified one becomes current."""
        current = self.latest_verified(slug)
        if current is None:
            raise ValueError(f"no verified version of {slug!r} to roll back")
        self.set_version_status(current.version_id, "retired")
        return self.latest_verified(slug)

    def start_run(self, version_id: str, agent: str | None = None,
                  params: dict[str, Any] | None = None) -> str:
        return self._add(Run(chop_version_id=version_id, agent=agent, params=params, owner_pid=os.getpid()))

    def fail_orphaned_runs(self, alive: Callable[[int], bool] | None = None) -> int:
        """Mark unfinished runs failed when the server process that ran them is gone (D20); a step it had started
        becomes uncertain when it could have sent something, else failed (D34)."""
        alive = alive or _python_alive
        with self._session.begin() as s:
            runs = s.scalars(select(Run).where(Run.state.not_in(TERMINAL_STATES))).all()
            dead = [r for r in runs if r.owner_pid != os.getpid() and not (r.owner_pid and alive(r.owner_pid))]
            for run in dead:
                run.state, run.ended_at = "failed", utc_now()
                started = s.execute(select(StepResult, Step.idempotent).join(Step, Step.id == StepResult.step_id)
                                    .where(StepResult.run_id == run.id, StepResult.outcome == "started")).all()
                for result, idempotent in started:
                    result.outcome = "failed" if idempotent else "uncertain"
                    result.error = {"code": "UNCERTAIN", "message": "the server stopped while this step was running"}
            return len(dead)

    def set_run_state(self, run_id: str, state: str) -> None:
        with self._session.begin() as s:
            run = s.get_one(Run, run_id)
            if run.state in TERMINAL_STATES:
                raise ValueError(f"run {run_id} already {run.state}")
            run.state = state
            if state == "running" and run.started_at is None:
                run.started_at = utc_now()
            if state in TERMINAL_STATES:
                run.ended_at = utc_now()

    def record_step_result(self, run_id: str, step_id: str, outcome: str, duration_ms: int | None = None,
                           error: dict[str, Any] | None = None, evidence: list[str] | None = None) -> str:
        """outcome 'started' is written before the step runs; its final outcome then replaces it (D34)."""
        with self._session.begin() as s:
            row = s.scalars(select(StepResult).where(StepResult.run_id == run_id, StepResult.step_id == step_id,
                                                     StepResult.outcome == "started")).first()
            if row is None:
                row = StepResult(run_id=run_id, step_id=step_id)
                s.add(row)
            row.outcome, row.duration_ms, row.error, row.evidence = outcome, duration_ms, error, evidence
            s.flush()
            return row.id

    def uncertain(self, slug: str) -> list[dict[str, Any]]:
        """Steps of this Chop's runs that may or may not have happened and the user has not cleared (D34)."""
        with self._session() as s:
            rows = s.execute(
                select(StepResult, Step.step_key, Step.action, Run.ended_at)
                .join(Step, Step.id == StepResult.step_id).join(Run, Run.id == StepResult.run_id)
                .join(ChopVersion, ChopVersion.id == Run.chop_version_id).join(Chop, Chop.id == ChopVersion.chop_id)
                .where(Chop.slug == slug, StepResult.outcome == "uncertain")).all()
            return [{"result_id": r.id, "run_id": r.run_id, "step_key": key, "action": action, "ended_at": ended,
                     "error": r.error} for r, key, action, ended in rows if not (r.error or {}).get("cleared")]

    def clear_uncertain(self, result_ids: list[str], note: str) -> None:
        with self._session.begin() as s:
            for row in s.scalars(select(StepResult).where(StepResult.id.in_(result_ids))):
                row.error = {**(row.error or {}), "cleared": note}

    def record_assist(self, run_id: str, agent: str, kind: str, request: dict[str, Any],
                      response: dict[str, Any] | None = None, step_result_id: str | None = None) -> str:
        return self._add(AgentAssist(run_id=run_id, agent=agent, kind=kind, request=request,
                                     response=response, step_result_id=step_result_id))

    def propose_repair(self, step_result_id: str, from_version_id: str, diff: dict[str, Any],
                       proposed_by: str, assist_id: str | None = None) -> str:
        return self._add(Repair(step_result_id=step_result_id, from_version_id=from_version_id,
                                diff=diff, proposed_by=proposed_by, assist_id=assist_id))

    def accept_repair(self, repair_id: str, to_version_id: str) -> None:
        """Call only after the new version's postconditions passed. Promotes it to verified."""
        with self._session.begin() as s:
            repair = s.get_one(Repair, repair_id)
            target = s.get_one(ChopVersion, to_version_id)
            if target.parent_id != repair.from_version_id:
                raise ValueError("repaired version must descend from the failing version")
            repair.to_version_id, repair.validated = to_version_id, True
            target.status = "verified"

    def audit(self, kind: str, detail: dict[str, Any], run_id: str | None = None) -> str:
        return self._add(AuditEvent(kind=kind, detail=detail, run_id=run_id))
