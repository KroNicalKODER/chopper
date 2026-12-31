"""Repair loop: failed run -> RepairRequest -> agent's RepairProposal -> validated draft -> replay -> verified.

Host-neutral: the models are plain pydantic, so any agent adapter (B18) can produce and consume them.
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from ..core.errors import ChopperError, Code
from ..core.redaction import get_redactor
from ..core.redaction.boundary import redact_value
from ..core.result import err, ok
from ..db.store import ChopStore, StepSpec
from ..surfaces.terminal import policy
from . import contract
from . import replay as replayer
from .record import IDEMPOTENT, SURFACE, make_step

RULES = [
    "Change as few steps as possible; usually only the failed step's $element keyword/path or $window title.",
    "Keep inputs in the recorded marker form ($bind, $window, $element) and placeholders as given.",
    "A failed browser_copy_text: call browser_copy_text(ref=...) on the held window and use its data.where.",
    "No new surfaces, no 'approved' inputs, no commands or apps that need approval, no isolated=false sessions.",
    "Inserted steps or changed actions that are not idempotent need the user's approval (user_approved=true).",
    "While the failed run is held open, Chopper continues it from the failed step (earlier steps do not run "
    "again) if no change touches a step before it; otherwise it replays the whole draft, which needs the user's "
    "approval when earlier steps have side effects. The draft becomes current only if its steps pass.",
    "While a run is held, inspect it (find_elements, find_near, get_ui_tree, screenshot) but do not act on it: "
    "a changed screen cancels the resume.",
]


class StepChange(BaseModel):
    op: Literal["replace", "insert", "delete"]
    step_key: str | None = Field(None, description="replace/delete: the step; insert: insert after it (None = first)")
    action: str | None = Field(None, description="tool name; replace keeps the old action when omitted")
    inputs: dict[str, Any] | None = Field(None, description="full tool arguments in marker form")

    @model_validator(mode="after")
    def _shape(self) -> StepChange:
        if self.op != "insert" and not self.step_key:
            raise ValueError(f"{self.op} needs step_key")
        if self.op == "replace" and self.inputs is None:
            raise ValueError("replace needs inputs")
        if self.op == "insert" and (not self.action or self.inputs is None):
            raise ValueError("insert needs action and inputs")
        return self


class RepairProposal(BaseModel):
    failed_step: str
    diagnosis: str = Field(description="what the evidence shows changed")
    changes: list[StepChange] = Field(min_length=1)
    expected_effect: str
    risk: Literal["low", "medium", "high"]
    approval_needed: bool
    why_minimal: str


class RepairRequest(BaseModel):
    run_id: str
    chop: str
    version: int
    failed_step: str
    error: dict[str, Any] | None
    bundle: dict[str, Any]
    steps: list[dict[str, Any]]
    directions: str = ""  # the user's own words about this Chop
    rules: list[str] = RULES


class Rejected(Exception):
    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def build_request(run_id: str, store: ChopStore) -> RepairRequest | None:
    loaded = _load(run_id, store)
    return loaded and loaded[2]


def _load(run_id: str, store: ChopStore) -> tuple[dict[str, Any], Any, RepairRequest] | None:
    fail = store.failure(run_id)
    if fail is None:
        return None
    view = store.version(fail["version_id"])
    bundle = next((json.loads(Path(p).read_text(encoding="utf-8")) for p in fail["evidence"]
                   if p.endswith("failure.json") and Path(p).is_file()), {})
    return fail, view, RepairRequest(
        run_id=run_id, chop=fail["chop"], version=fail["version"], failed_step=fail["step_key"],
        error=fail["error"], bundle=bundle, directions=get_redactor().redact(store.directions(fail["chop"])) or "",
        steps=[{"step_key": s.step_key, "surface": s.surface, "action": s.action, "inputs": s.inputs,
                "idempotent": s.idempotent, "requires_approval": bool((s.preconditions or {}).get("requires_approval"))}
               for s in view.steps])


def patch(steps: list[StepSpec], changes: list[StepChange]) -> tuple[list[StepSpec], list[str]]:
    """Apply changes; raise Rejected on any permission expansion. Returns (steps, side effects needing approval)."""
    out, reasons, side_effects = list(steps), [], []
    surfaces = {s.surface for s in steps}
    used = [int(s.step_key[1:]) for s in steps if s.step_key[1:].isdigit()]
    next_key = max(used, default=0) + 1
    for change in changes:
        keys = [s.step_key for s in out]
        if change.step_key and change.step_key not in keys:
            reasons.append(f"unknown step_key {change.step_key!r}")
            continue
        at = keys.index(change.step_key) if change.step_key else -1
        if change.op == "delete":
            del out[at]
            continue
        old = out[at] if change.op == "replace" else None
        action = change.action or old.action
        inputs = change.inputs or {}
        problem = _check(action, inputs, surfaces)
        if problem:
            reasons.append(f"{change.op} {change.step_key or 'at start'}: {problem}")
            continue
        if action not in IDEMPOTENT and (old is None or old.action != action):
            side_effects.append(f"{change.op} {action} ({change.step_key or 'at start'})")
        if old:
            out[at] = dataclasses.replace(make_step(old.step_key, action, redact_value(inputs)),
                                          preconditions=old.preconditions)
        else:
            out.insert(at + 1, make_step(f"s{next_key:03d}", action, redact_value(inputs)))
            next_key += 1
    if not out:
        reasons.append("the patched version has no steps")
    if (problem := contract.broken(contract.of(out))) and not contract.broken(contract.of(steps)):
        reasons.append(problem)
    if reasons:
        raise Rejected(reasons)
    return out, side_effects


def _check(action: str, inputs: dict[str, Any], surfaces: set[str]) -> str | None:
    if action not in SURFACE:
        return f"{action!r} is not a replayable action"
    if SURFACE[action] not in surfaces:
        return f"adds the {SURFACE[action]} surface"
    if _has_key(inputs, "approved"):
        return "inputs may not carry approvals"
    if action == "start_session" and inputs.get("isolated") is False:
        return "a live-desktop session needs the user's approval; re-record instead"
    if action in ("run_command", "launch_app"):
        try:
            argv = get_redactor().resolve_argv(list(inputs.get("argv") or []))
        except ChopperError as exc:
            return exc.message
        verdict = policy.classify(argv)
        if verdict["requires_approval"]:
            return f"argv needs approval ({verdict['risk']}: {[f['rule'] for f in verdict['findings']]})"
    return None


def _has_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        return key in value or any(_has_key(v, key) for v in value.values())
    return isinstance(value, list) and any(_has_key(v, key) for v in value)


def apply(run_id: str, proposal: RepairProposal, store: ChopStore, tools: replayer.Tools, agent: str,
          user_approved: bool = False) -> dict[str, Any]:
    loaded = _load(run_id, store)
    if loaded is None:
        return err(Code.NOT_FOUND, f"run {run_id!r} has no failed step to repair")
    fail, view, request = loaded
    if proposal.failed_step != request.failed_step:
        return err(Code.POLICY, f"run {run_id} failed at {request.failed_step}, not {proposal.failed_step}")
    assist_id = store.record_assist(run_id, agent, "propose_repair", request.model_dump(), proposal.model_dump(),
                                    fail["step_result_id"])
    old = {s.step_key: s.inputs for s in view.steps}
    diff = {"changes": [c.model_dump() for c in proposal.changes],
            "before": {c.step_key: old.get(c.step_key) for c in proposal.changes if c.op != "insert"}}
    try:
        steps, side_effects = patch(view.steps, proposal.changes)
    except Rejected as exc:
        repair_id = store.propose_repair(fail["step_result_id"], view.version_id, {**diff, "rejected": exc.reasons},
                                         agent, assist_id)
        return err(Code.POLICY, "repair rejected: it would expand permissions", {"reasons": exc.reasons,
                                                                              "repair_id": repair_id})
    repair_id = store.propose_repair(fail["step_result_id"], view.version_id, diff, agent, assist_id)
    blocked = replayer.resumable(run_id, steps, store)
    if blocked:  # a full replay repeats every step that already ran before the failure
        failed_at = [s.step_key for s in view.steps].index(request.failed_step)
        side_effects += [f"re-run {s.action} ({s.step_key})" for s in view.steps[:failed_at] if not s.idempotent]
    if side_effects and not user_approved:
        return err(Code.POLICY, "repair has side effects; show them to the user and pass user_approved=true "
                   "only if they agree", {"side_effects": side_effects, "repair_id": repair_id,
                                               "resume_blocked": blocked})
    if blocked:
        replayer.release(store, run_id)  # the full replay supersedes the held run: close its sessions and windows
    version_id = store.add_version(view.chop_id, steps, "repair", view.version_id)
    draft = store.version(version_id)
    version = draft.version
    result = replayer.resume(run_id, draft, store, agent) if not blocked else \
        replayer.replay(request.chop, store, tools, version_id=version_id, agent=agent,
                        params=fail.get("params"))
    if not result["ok"]:
        return err(Code.REPLAY, f"repaired version {version} failed its replay and stays a draft",
                   {"repair_id": repair_id, "version": version, "replay": result["error"]})
    store.accept_repair(repair_id, version_id)
    return ok({"repair_id": repair_id, "chop": request.chop, "version": version, "status": "verified",
               "replay": result["data"]}, run_id=result["data"]["run_id"])


if __name__ == "__main__":
    base = [make_step("s001", "start_session", {}), make_step("s002", "set_value", {"session_id": {"$bind": "s1"}})]
    swapped, fx = patch(base, [StepChange(op="replace", step_key="s002", inputs={"value": "x"})])
    assert swapped[1].inputs == {"value": "x"} and not fx
    _, fx = patch(base, [StepChange(op="insert", step_key="s001", action="invoke", inputs={})])
    assert fx == ["insert invoke (s001)"]
    for bad in (StepChange(op="insert", action="browser_click", inputs={"ref": "e1"}),
                StepChange(op="replace", step_key="s002", inputs={"approved": True}),
                StepChange(op="insert", action="start_session", inputs={"isolated": False})):
        try:
            patch(base, [bad])
        except Rejected:
            continue
        raise AssertionError(f"accepted {bad}")
    term = [make_step("s001", "run_command", {"argv": ["python", "--version"]})]
    try:
        patch(term, [StepChange(op="insert", step_key="s001", action="run_command",
                                inputs={"argv": ["msiexec", "/i", "x.msi", "/quiet"]})])
        raise AssertionError("accepted an installer argv")
    except Rejected as exc:
        assert "argv needs approval" in exc.reasons[0], exc.reasons
    assert not make_step("s001", "browser_type", {"ref": "e1", "submit": True}).idempotent
    print("repair self-check: PASS")
