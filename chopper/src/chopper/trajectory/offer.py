"""When a job ends: ask the user whether to save it as a Chop. The steps wait in a file next to the task, so the Chopper app
can save them on the user's click even when the agent that did the job is gone. Nothing reaches the database before that."""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict

from ..core import usertasks
from ..core.redaction import get_redactor
from ..core.paths import LOGS_DIR
from ..core.settings import replay_settings
from ..db.store import ChopStore, StepSpec
from .cards import may_send
from .record import JOB, param_names, save_steps, what

OFFERS_DIR = LOGS_DIR / "offers"


def ask(store: ChopStore, slug: str, title: str, directions: str, params: dict[str, str] | None,
        leave_out: list[str] | None) -> usertasks.UserTask:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,59}", slug):
        raise ValueError("save_as: lowercase letters, digits and '-', like 'order-form'")
    if not title.strip():
        raise ValueError("title must say in a few words what the Chop does")
    if len(directions) > replay_settings().directions_max_chars:
        raise ValueError(f"directions: at most {replay_settings().directions_max_chars} characters")
    steps = JOB.job_specs(params, leave_out)
    offer = uuid.uuid4().hex
    OFFERS_DIR.mkdir(parents=True, exist_ok=True)
    (OFFERS_DIR / f"{offer}.json").write_text(
        json.dumps({"slug": slug, "directions": directions, "steps": [asdict(s) for s in steps]}), encoding="utf-8")
    red = get_redactor()
    return usertasks.create("save_chop", f"agent:{os.getpid()}", red.redact(title.strip()), {}, detail={
        "offer": offer, "slug": slug, "directions": red.redact(directions.strip()),
        "inputs": sorted(param_names([s.inputs for s in steps])), "may_send": any(may_send(s) for s in steps),
        "new_version": store.latest_verified(slug) is not None,
        "steps": [f"{s.action.replace('browser_', '').replace('_', ' ')}  {what(s.inputs)}".strip() for s in steps]})


def _file(task: usertasks.UserTask):
    return OFFERS_DIR / f"{re.sub(r'[^0-9a-f]', '', str(task.detail.get('offer')))}.json"


def answer(store: ChopStore, task: usertasks.UserTask, save: bool, title: str = "") -> None:
    """The user's click in the Chopper app. title: the name they gave it."""
    result = None
    if save:
        data = json.loads(_file(task).read_text(encoding="utf-8"))
        version = save_steps(store, data["slug"], title or task.reason, data["directions"], [StepSpec(**s) for s in data["steps"]])
        result = {"slug": data["slug"], "version": version}
    store.audit("job_saved_as_chop" if save else "job_not_saved", {"task_id": task.id, "slug": task.detail.get("slug")})
    usertasks.update(task.id, state="approved" if save else "rejected", result=result)
    _file(task).unlink(missing_ok=True)
