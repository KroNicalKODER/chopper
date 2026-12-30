"""Tasks for the user: things only the user may do (log in, solve a captcha, approve or review a submit).

A Chopper process creates a task as a file under logs/tasks/; the Chopper app lists every process's open tasks under the
screen they belong to and writes the user's decision next to it; the creating process's Runner consumes the decision and
calls the handler registered for it (raise the window, run the approved action, ...). The agent never decides a task.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Literal, TypeVar

from pydantic import BaseModel, Field

from .changes import Signal, signal
from .paths import LOGS_DIR
from .settings import tasks_settings

M = TypeVar("M", bound=BaseModel)
TASK_DIR = LOGS_DIR / "tasks"
Kind = Literal["login", "captcha", "review", "approve", "question", "file", "picture", "save_chop", "close_windows"]
APP_KINDS = ("save_chop", "close_windows")  # asked when a job ends; the Chopper app acts on them, so the asker may be gone
State = Literal["pending", "showing", "running", "approved", "rejected", "done", "failed", "expired", "lapsed"]
FINAL = {"approved", "rejected", "done", "failed", "expired", "lapsed"}
DecisionName = Literal["show", "done", "approve", "reject", "answer", "file", "always"]  # always: a picture task


class UserTask(BaseModel):
    id: str
    pid: int
    kind: Kind
    screen: str  # "browser:<pid>_<window>" or "desktop:<desktop name>": the screen card it is shown under
    reason: str
    window: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)  # what would happen, shown to the user (already redacted)
    look: dict[str, Any] | None = None  # {file, box}: a picture of what is asked about, for the user only, deleted with the answer
    batch: str | None = None
    state: State = "pending"
    result: dict[str, Any] | None = None
    seen: bool = False  # the agent has been told the outcome
    dismissed: bool = False  # the user closed the "lapsed" notice in the Chopper app
    created: float = Field(default_factory=time.time)
    updated: float = Field(default_factory=time.time)


class Decision(BaseModel):
    id: str
    decision: DecisionName
    answer: str | None = None  # the user's typed answer (question) or the saved file's name (file)


def _path(task_id: str, suffix: str = ".json") -> Path:
    return TASK_DIR / f"{task_id}{suffix}"


def _write(path: Path, model: BaseModel) -> None:
    TASK_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(model.model_dump_json(), encoding="utf-8")
    for attempt in range(40):  # Windows refuses the replace while another process (the Chopper app) reads the file
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)


def read_file(path: Path, kind: type[M]) -> M | None:
    for attempt in range(20):  # refused for a moment while another process replaces the file: it is still there
        try:
            return kind.model_validate_json(path.read_text(encoding="utf-8"))
        except PermissionError:
            time.sleep(0.01 if attempt < 19 else 0)
        except (OSError, ValueError):
            return None
    return None


def save_look(jpg: bytes) -> str:
    TASK_DIR.mkdir(parents=True, exist_ok=True)
    name = f"look_{uuid.uuid4().hex}.jpg"
    (TASK_DIR / name).write_bytes(jpg)
    return name


def drop_look(look: dict[str, Any] | None) -> None:
    for _ in range(40 if look else 0):
        try:
            return (TASK_DIR / Path(look["file"]).name).unlink(missing_ok=True)
        except PermissionError:  # the app is reading it
            time.sleep(0.05)


def _read(path: Path) -> UserTask | None:
    return read_file(path, UserTask)


def get(task_id: str) -> UserTask | None:
    return _read(_path(task_id))


def update(task_id: str, **fields: Any) -> UserTask | None:
    task = get(task_id)
    if task is None:
        return None
    if fields.get("state") in FINAL and task.look:
        drop_look(task.look)
        fields["look"] = None
    task = task.model_copy(update={**fields, "updated": time.time()})
    _write(_path(task_id), task)
    return task


def all_tasks() -> list[UserTask]:
    out = []
    for p in TASK_DIR.glob("*.json"):
        if p.name.endswith(".decision.json"):
            continue
        if task := _read(p):
            out.append(task)
    return sorted(out, key=lambda t: t.created)


def owner_alive(pid: int, since: float) -> bool:
    """The process that made something at `since` still runs; a later process reusing its pid does not count."""
    try:
        import psutil
        return psutil.Process(pid).create_time() <= since + 1  # create_time is rounded
    except ImportError:
        return True
    except Exception:  # NoSuchProcess, AccessDenied on a foreign process
        return False


def open_tasks() -> list[UserTask]:
    """Tasks still waiting for the user, from live Chopper processes only."""
    return [t for t in all_tasks() if t.state not in FINAL and (t.kind in APP_KINDS or owner_alive(t.pid, t.created))]


def lapsed_notices() -> list[UserTask]:
    """Approvals that lapsed recently (B22): the user clicked Approve and must see that nothing was done."""
    since = time.time() - tasks_settings().lapsed_notice_s
    return [t for t in all_tasks() if t.state == "lapsed" and not t.dismissed and t.updated >= since]


def decide(task_id: str, decision: DecisionName, answer: str | None = None) -> None:
    """The Chopper app: record the user's click; the task's own process applies it."""
    d = Decision(id=task_id, decision=decision, answer=answer)
    _DECIDED.add(_digest(d))
    _write(_path(task_id, ".decision.json"), d)


_DECIDED: set[str] = set()  # clicks this process recorded and nobody applied yet


def _digest(d: Decision) -> str:
    return hashlib.sha256(d.model_dump_json().encode()).hexdigest()


def confirm(digest: str) -> bool:
    """This process recorded that click; true once."""
    try:
        _DECIDED.remove(digest)
        return True
    except KeyError:
        return False


def _genuine(d: Decision) -> bool | None:
    """The user clicked it: this process or the running Chopper app says so. The file alone proves nothing, any program can
    write one. None: the app did not answer, ask again."""
    from ..viewer import settings as viewer_settings

    if confirm(_digest(d)) or not viewer_settings.LOCK:
        return True
    try:
        c = http.client.HTTPConnection("127.0.0.1", viewer_settings.PORT, timeout=5)
        c.request("POST", "/api/confirm", json.dumps({"digest": _digest(d)}),
                  {"X-Chopper": "1", "Content-Type": "application/json"})
        r = c.getresponse()
        return json.loads(r.read()).get("confirmed") is True if r.status == 200 else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


# -- the creating process's side -----------------------------------------------------

Handler = Callable[[UserTask], dict[str, Any] | None]
_BATCH = threading.local()  # replay_many: tasks its runs create are shown as one group


def current_batch() -> str | None:
    return getattr(_BATCH, "id", None)


def set_batch(batch: str | None) -> None:
    _BATCH.id = batch
_HANDLERS: dict[str, dict[str, Handler]] = {}
_LOCK = threading.Lock()
_RUNNER: threading.Thread | None = None
_ASKED: set[str] = set()  # this process's tasks whose outcome the agent may not know yet
# Said with every question: an agent outside the app cannot be woken once it has ended its turn
NEXT = ("do other work first if there is any, then call wait_for_user_tasks, again if it times out, and do not end your turn "
        "before the user has answered: their answer cannot wake you")
_INFLIGHT: set[str] = set()  # tasks whose decision is being applied, each on its own thread


def create(kind: Kind, screen: str, reason: str, handlers: dict[str, Handler], window: str | None = None,
           detail: dict[str, Any] | None = None, batch: str | None = None, look: dict[str, Any] | None = None) -> UserTask:
    if "{{" in reason:  # the agent wrote it with hidden names; the user must know what is meant
        from .redaction import get_redactor
        reason = get_redactor().for_user(reason)
    task = UserTask(id=f"task_{uuid.uuid4().hex[:10]}", pid=os.getpid(), kind=kind, screen=screen, reason=reason,
                    window=window, detail=detail or {}, batch=batch, look=look)
    with _LOCK:
        _HANDLERS[task.id] = handlers
        if kind not in APP_KINDS:
            _ASKED.add(task.id)
    _write(_path(task.id), task)
    _ensure_runner()
    if tasks_settings().open_viewer:
        _open_viewer()
    return task


def _apply(d: Decision) -> None:
    task = get(d.id)
    if task is None or task.state in FINAL:
        return
    if d.decision in ("answer", "file"):  # a question or a file from the user: that is the result, nothing to run
        update(d.id, state="done", result={"answer" if d.decision == "answer" else "file": d.answer or ""})
        with _LOCK:
            _HANDLERS.pop(d.id, None)
        return
    handler = _HANDLERS.get(d.id, {}).get(d.decision)
    if d.decision == "always" and handler is None:
        return
    if d.decision == "approve" and handler:
        update(d.id, state="running")  # an approved install can take minutes; a replay keeps waiting meanwhile
    try:
        result = handler(task) if handler else None
    except Exception as exc:  # the handler failed: the task fails, the agent is told
        update(d.id, state="failed", result={"error": f"{type(exc).__name__}: {exc}"})
        return
    state = {"show": "showing", "done": "done", "approve": "approved", "always": "approved",
             "reject": "rejected"}[d.decision]
    if d.decision == "approve" and result is not None and not result.get("ok", True):
        state = "lapsed" if ((result.get("error") or {}).get("details") or {}).get("lapsed") else "failed"
    update(d.id, state=state, result=result)
    if state in FINAL:
        with _LOCK:
            _HANDLERS.pop(d.id, None)


def _poll_once() -> bool:
    """Start what the user decided; True when something has to be tried again."""
    again = False
    for p in TASK_DIR.glob("*.decision.json"):
        task_id = p.name[: -len(".decision.json")]
        if task_id not in _HANDLERS:
            continue
        if task_id in _INFLIGHT:
            again = True
            continue
        try:
            d = Decision.model_validate_json(p.read_text(encoding="utf-8"))
            genuine = _genuine(d)
            if genuine is None:
                again = True
                continue
            p.unlink(missing_ok=True)
            if not genuine:
                print(f"task {task_id}: ignored a decision the Chopper app does not know", file=sys.stderr)
                continue
        except (OSError, ValueError):
            again = True
            continue
        _INFLIGHT.add(task_id)  # a second click while it runs waits, then finds the task final
        threading.Thread(target=_apply_once, args=(d,), daemon=True, name=f"chopper-task-{task_id}").start()
    return again


def _apply_once(d: Decision) -> None:
    try:
        _apply(d)
    finally:
        _INFLIGHT.discard(d.id)


def changed() -> Signal:
    """Wakes when a task or a decision was written, by any Chopper process."""
    return signal(TASK_DIR)


def _run() -> None:
    while True:
        seen, again = changed().n, False
        try:
            again = bool(_HANDLERS) and _poll_once()
        except Exception:
            again = True  # a bad file must not stop the runner
        changed().wait(seen, tasks_settings().poll_s if again else tasks_settings().recheck_s)


def _ensure_runner() -> None:
    global _RUNNER
    with _LOCK:
        if _RUNNER is None or not _RUNNER.is_alive():
            _RUNNER = threading.Thread(target=_run, daemon=True, name="chopper-user-tasks")
            _RUNNER.start()


def wait(task_ids: list[str] | None, timeout_s: float) -> list[UserTask]:
    """Block until any of the tasks (default: this process's unseen ones) is final or the timeout passes."""
    deadline = time.monotonic() + timeout_s
    while True:
        seen = changed().n
        mine = [t for t in all_tasks() if t.pid == os.getpid() and (t.id in task_ids if task_ids is not None else t.kind not in APP_KINDS)]
        done = [t for t in mine if t.state in FINAL and not t.seen]
        if done or time.monotonic() >= deadline or not mine:
            for t in done:
                update(t.id, seen=True)
            return [get(t.id) or t for t in mine]
        changed().wait(seen, min(deadline - time.monotonic(), tasks_settings().recheck_s))


def view(t: UserTask) -> dict[str, Any]:
    """A task as the agent is told about it."""
    return {"task_id": t.id, "kind": t.kind, "reason": t.reason, "window": t.window, "state": t.state, "result": t.result}


def news() -> list[UserTask]:
    """This process's tasks the user has settled and the agent was not told about; from now on it was."""
    out = []
    for task_id in list(_ASKED):
        t = get(task_id)
        if t is None or t.seen or t.state == "expired":
            _ASKED.discard(task_id)
        elif t.state in FINAL:
            _ASKED.discard(task_id)
            update(task_id, seen=True)
            out.append(t)
    return out


def untold(max_age_s: float) -> list[UserTask]:
    """Settled by the user, but the agent has not picked it up (it may have stopped working)."""
    since = time.time() - max_age_s
    return [t for t in all_tasks() if t.state in FINAL and t.state != "expired" and not t.seen and t.kind not in APP_KINDS
            and t.updated >= since and owner_alive(t.pid, t.created)]


def cancel(task_id: str) -> None:
    """The creator gave up on it (window closed, run cancelled)."""
    with _LOCK:
        _HANDLERS.pop(task_id, None)
    task = get(task_id)
    if task and task.state not in FINAL:
        update(task_id, state="expired", seen=True)


def _open_viewer() -> None:
    """Start the Chopper app (detached) and open it when nothing answers on its port, so the user sees the task."""
    import subprocess

    from ..viewer import settings as viewer_settings

    port = viewer_settings.PORT
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        c.request("GET", "/api/first-run", headers={"Host": f"127.0.0.1:{port}"})
        c.getresponse().read()
        return
    except OSError:
        pass
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen([sys.executable, "-m", "chopper"], creationflags=flags, close_fds=True, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
