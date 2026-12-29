"""Task pack tools: list packs, open one (sources first, tool order, playbook), run its flow, answer its questions."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import ValidationError

from ..core.errors import Code
from ..core.redaction.boundary import redact_result
from ..core.result import err, ok
from ..packs import engine
from ..trajectory import replay as replayer
from ..trajectory.record import RECORDER
from .tools_chops import TOOLS, _store


def _load(name: str) -> engine.Pack | dict[str, Any]:
    try:
        return engine.get(name)
    except KeyError as exc:
        return err(Code.NOT_FOUND, str(exc))
    except (ValidationError, ValueError) as exc:
        return err(Code.POLICY, f"a pack file is invalid: {exc}")


def _run_chop(slug: str, params: dict[str, str] | None) -> dict[str, Any]:
    return replayer.replay(slug, _store(), TOOLS, params=params)


def register(server) -> None:
    @server.tool(
        name="list_packs",
        description="List task packs (job applications, shopping, drawing, ...). Call this first for any task; if a "
                    "pack fits, open_pack it and follow it.",
    )
    def list_packs() -> dict[str, Any]:
        try:
            packs = engine.load_all()
        except (ValidationError, ValueError) as exc:
            return err(Code.POLICY, f"a pack file is invalid: {exc}")
        return ok({"packs": [{"name": p.name, "title": p.title, "description": p.description,
                              "inputs": {k: i.description for k, i in p.inputs.items()}, "has_flow": bool(p.flow)}
                             for p in packs.values()]})

    @server.tool(
        name="open_pack",
        description=(
            "Open a task pack: its sources (check them first, in order; go elsewhere only when they do not have it), "
            "preferred and avoided tools, playbook, and flow. Opening it also adds the pack's approve_words to the "
            "guardrails for this session. If the pack has a flow and all its Chops exist, use run_pack."
        ),
    )
    def open_pack(name: str) -> dict[str, Any]:
        pack = _load(name)
        if isinstance(pack, dict):
            return pack
        engine.activate(pack)
        have = {c["slug"] for c in _store().list_chops()}
        missing = sorted(set(pack.chops()) - have)
        return ok({**pack.model_dump(exclude={"flow", "windows_only"}, by_alias=True), "flow_chops": pack.chops(),
                   "missing_chops": missing, "can_run_flow": bool(pack.flow) and not missing})

    @server.tool(
        name="run_pack",
        description=(
            "Run a pack's flow: its Chops replay with no model calls; it pauses only at a question (state waiting, "
            "pause.kind ask: answer with continue_pack, exactly the fields in pause.want) or a failed Chop "
            "(state failed: repair it with repair_request/repair_apply, then continue_pack action=retry, or stop). "
            "Answers are cached per pack, so the same question is not asked again."
        ),
    )
    def run_pack(name: str, inputs: dict[str, str] | None = None) -> dict[str, Any]:
        if RECORDER.active:
            return err(Code.POLICY, "stop or cancel the recording before running a pack")
        pack = _load(name)
        if isinstance(pack, dict):
            return pack
        engine.activate(pack)
        try:
            run = engine.start(pack, inputs or {}, _run_chop)
        except ValueError as exc:
            return err(Code.POLICY, str(exc))
        return redact_result(ok(run.view()))

    @server.tool(
        name="continue_pack",
        description="Continue a paused pack run: action=answer with answer={...} at a question; action=retry or stop "
                    "at a failed Chop; action=stop also ends a run waiting for an answer. Works after a restart too: "
                    "the run is rebuilt from its journal without running finished Chops again.",
    )
    def continue_pack(run_id: str, action: Literal["answer", "retry", "stop"] = "answer",
                      answer: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            run = engine.proceed(run_id, action, answer, _run_chop)
        except KeyError as exc:
            return err(Code.NOT_FOUND, str(exc))
        except ValueError as exc:
            return err(Code.POLICY, str(exc))
        return redact_result(ok(run.view()))
