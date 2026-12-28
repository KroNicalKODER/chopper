"""Tasks for the user (core/usertasks): the agent creates them through surface tools and waits for their outcome here."""
from __future__ import annotations

import os

from typing import Any

from ..core import usertasks
from ..core.redaction.boundary import redact_result
from ..core.errors import Code
from ..core.result import err, ok
from ..core.settings import tasks_settings
from ..surfaces.browser import surface


def register(server) -> None:
    @server.tool(
        name="list_vault_keys",
        description="List the user's vault entries: key, label, kind (personal or credential). Never values. To type "
                    "one, put {{vault:<key>}} in any text argument (e.g. browser_type text); Chopper fills the value in "
                    "at that moment and masks it in every result. A key that is missing: ask the user to add it in "
                    "the Chopper app's Vault view. Never ask the user to tell you a password.",
    )
    def list_vault_keys() -> dict[str, Any]:
        from ..db import vault_store
        return ok({"items": [{k: i[k] for k in ("key", "label", "category")} for i in vault_store.list_items()]})

    @server.tool(
        name="wait_for_user_tasks",
        description=(
            "Wait until the user finishes a task you gave them (a login, captcha or review from request_user_browser, "
            "or an approval a guarded action asked for). Returns when any of task_ids (default: all of yours) is "
            "final, or after timeout_s: data.tasks [{task_id, kind, reason, window, state, result}]; state is approved, "
            "rejected, done, failed or expired when final, pending/showing while waiting. Work on other windows first; "
            "call this when nothing else is left. An approved action has already been done by Chopper: its result is "
            "in result, do not repeat it."
        ),
    )
    def wait_for_user_tasks(task_ids: list[str] | None = None, timeout_s: float = 120.0) -> dict[str, Any]:
        tasks = usertasks.wait(task_ids, max(0.0, min(timeout_s, tasks_settings().wait_max_s)))
        waiting = any(t.state not in usertasks.FINAL for t in tasks)
        return redact_result(ok({"tasks": [usertasks.view(t) for t in tasks], **({"next": usertasks.NEXT} if waiting else {})}))

    @server.tool(
        name="ask_user",
        description=(
            "Ask the user a question only they can answer (years of experience, notice period, expected salary, which "
            "jobs to skip...). It shows under the window's screen in the Chopper app (or in 'Tasks for you' when window "
            "is not given) with a box to type the answer. Returns data.task_id at once; the answer arrives through "
            "wait_for_user_tasks as result.answer. Check read_profile's standard answers first."
        ),
    )
    def ask_user(question: str, window: str | None = None) -> dict[str, Any]:
        if not question.strip():
            return err(Code.POLICY, "question must not be empty")
        w = surface._WINDOWS.get(window) if window else None
        screen = f"browser:{w.key}" if w else f"agent:{os.getpid()}"
        task = usertasks.create("question", screen, question.strip(), {}, window=window)
        return ok({"waiting_for_user": True, "task_id": task.id})

    @server.tool(
        name="ask_user_for_file",
        description=(
            "Ask the user for a file of any kind (a CSV list, a resume, a photo...). The Chopper app shows a "
            "'Choose file' button under the window's screen (or in 'Tasks for you'). Returns data.task_id at once; when "
            "they send it, wait_for_user_tasks gives result.file: a name you can pass to browser_upload or read_document."
        ),
    )
    def ask_user_for_file(prompt: str, window: str | None = None) -> dict[str, Any]:
        if not prompt.strip():
            return err(Code.POLICY, "prompt must say which file you need")
        w = surface._WINDOWS.get(window) if window else None
        screen = f"browser:{w.key}" if w else f"agent:{os.getpid()}"
        task = usertasks.create("file", screen, prompt.strip(), {}, window=window)
        return ok({"waiting_for_user": True, "task_id": task.id})
