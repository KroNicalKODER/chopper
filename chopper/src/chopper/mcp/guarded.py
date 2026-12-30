"""Turn a guarded action (a surface returned Code.APPROVAL) into a task for the user (core/guard.py, core/usertasks.py).

The task's approve handler runs exactly that action again with guarded=False, records it as a step that needs approval
when a recording is on, and stores the redacted result in the task. The agent only gets the task id.
"""
from __future__ import annotations

from typing import Any, Callable

from ..core import usertasks
from ..core.errors import Code
from ..core.redaction.boundary import redact_result
from ..core.result import err
from ..trajectory.record import observe


_open: dict[str, str] = {}  # what was asked -> its task, this process only


def ask(tool: str, args: dict[str, Any], out: dict[str, Any], run: Callable[[], dict[str, Any]],
        extra: dict[str, usertasks.Handler] | None = None,
        fingerprint: Callable[[], str | None] | None = None) -> dict[str, Any]:
    """out is the surface result; when it asks for approval, create the user task and return its id instead.
    fingerprint: the screen's fields as the user is asked; on Approve a different one lapses the task (B22)."""
    e = out.get("error") or {}
    if out.get("ok") or e.get("code") != Code.APPROVAL or "task_id" in (e.get("details") or {}):
        return out
    d = e["details"]
    look, mark = d.pop("look", None), d.pop("mark", None)  # for the user, never for the agent
    # shortcut: a screen that cannot be fingerprinted at ask time is not checked; log it if that ever matters
    base = fingerprint() if fingerprint else None
    key = repr((tool, args, d["screen"], base))
    if not usertasks.current_batch() and (open_id := _open.get(key)) and (same := usertasks.get(open_id)) and same.state not in usertasks.FINAL:
        usertasks.drop_look(look)
        return _waiting(same.id, d)  # asked again while the user still has the question: one question is enough
    reviewed: list[bool] = []
    extra = dict(extra or {})
    if "show" in extra:  # the user opened the window from the card: their Approve covers what they see now
        show = extra["show"]

        def shown(t: usertasks.UserTask) -> dict[str, Any] | None:
            reviewed.append(True)
            out = show(t)
            if mark:
                mark()  # its own failure is an error result, nothing the user has to know
            return out
        extra["show"] = shown

    def audit(task: usertasks.UserTask, decision: str, result: dict[str, Any] | None = None) -> None:
        from .tools_chops import _store
        try:
            _store().audit("user_" + decision, {"task_id": task.id, "tool": tool, "reason": task.reason,
                                                "detail": task.detail, "ok": None if result is None else result.get("ok")})
        except Exception:
            pass  # the action already ran: never report it as failed over the audit row

    def approve(task: usertasks.UserTask) -> dict[str, Any]:
        if base is not None and not reviewed and fingerprint() != base:
            audit(task, "lapsed")
            return err(Code.APPROVAL, "not done: the screen changed after the user was asked (a field, a choice or "
                       "the page address). Look at it again and ask again if it is still right.", {"lapsed": True})
        result = run()
        if result.get("ok"):
            observe(tool, {**args, "approved": True}, result)  # replays ask the user again at this step
        audit(task, "approved", result)
        return redact_result(result)

    def reject(task: usertasks.UserTask) -> dict[str, Any]:
        audit(task, "rejected")
        return {"ok": True}

    handlers: dict[str, usertasks.Handler] = {"approve": approve, "reject": reject, **extra}
    task = usertasks.create("approve", d["screen"], d["reason"], handlers, window=d.get("window"),
                            detail=d.get("detail") or {}, batch=usertasks.current_batch(), look=look)
    _open[key] = task.id
    return _waiting(task.id, d)


def _waiting(task_id: str, d: dict[str, Any]) -> dict[str, Any]:
    return err(Code.APPROVAL, "waiting for the user's approval in the Chopper app: " + d["reason"],
               {"task_id": task_id, "window": d.get("window"), "next": usertasks.NEXT + ". An approved action is "
                "already done then"})
