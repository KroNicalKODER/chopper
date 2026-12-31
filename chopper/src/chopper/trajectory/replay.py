"""Deterministic replay of the latest verified Chop version, no model calls (DB.md D17)."""
from __future__ import annotations

import inspect
import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping, get_type_hints
from urllib.parse import urlparse

from pydantic import TypeAdapter

from ..core.errors import ChopperError, Code
from ..core.paths import ARTIFACTS_DIR, RUN_SCREENS_DIR
from ..core.redaction import get_redactor
from ..core.result import err, ok
from ..core import clips, usertasks
from ..core.settings import browser_settings, guard_settings, repair_settings, replay_settings, tasks_settings
from ..db.store import ChopStore
from . import contract
from .cards import browser_windows
from .record import LEAF_NAME, at_home, name_mark, norm, param_names, portable, shown, target_key

Tools = Mapping[str, Callable[..., dict[str, Any]]]
UNCERTAIN_CODES = {Code.TIMEOUT, Code.SESSION, Code.PROTOCOL}  # a sending step that ended so may have sent (D34)
_DOUBT_LOCK = threading.Lock()


# steps after which a page may show a new text to copy (browser_type only with submit)
_ACTS = {"browser_click", "browser_press_key", "browser_check", "browser_select_option"}


log = logging.getLogger(__name__)


class _Resolve(Exception):
    def __init__(self, message: str, target: dict[str, Any] | None = None, anchor: str | None = None,
                 **details: Any) -> None:
        super().__init__(message)
        self.target, self.anchor, self.details = target, anchor, details


def _call(tools: Tools, name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = tools[name]
    hints = get_type_hints(fn)
    return fn(**{k: TypeAdapter(hints[k]).validate_python(v) if k in hints else v for k, v in args.items()})


class _Run:
    def __init__(self, tools: Tools, params: dict[str, Any] | None = None, window: str | None = None) -> None:
        self.tools = tools
        self.shared = window  # the caller's own window: used as it is and left open
        self.clips: dict[str, str] = {}
        self.folder = clips.new_folder()
        self.ran: dict[str, contract.Ran] = {}  # commands that got data, for the side-by-side test
        self.copied: dict[str, dict[str, Any]] = {}  # the same texts redacted and cut, for the result
        self.marks: dict[str, tuple[Any, str | None]] = {}  # copy step -> its place and what it held before the page was acted on
        self.emptied: dict[str, str] = {}  # field the page emptied after it was typed -> its name
        self.params = params or {}
        self.sessions: dict[str, str] = {}
        self.desktops: list[str] = []  # hidden desktops this run opened
        self.ended: set[str] = set()
        self.windows: list[dict[str, Any]] = []
        self.tag = uuid.uuid4().hex[:8]
        self.browser_windows: set[str] = set()  # this run's own browser windows, closed at cleanup
        self.last_ref: dict[str, str] = {}  # target_key -> last element re-found on it

    def resolve(self, value: Any) -> Any:
        if isinstance(value, list):
            return [self.resolve(v) for v in value]
        if isinstance(value, str):
            return at_home(value)
        if not isinstance(value, dict):
            return value
        if "$bind" in value:
            if value["$bind"] not in self.sessions:
                raise _Resolve("session binding was never produced", bind=value["$bind"])
            return self.sessions[value["$bind"]]
        if "$window" in value:
            return self._window(value["$window"])
        if "$element" in value:
            return self._element(value["$element"])
        if "$param" in value:
            return self.params[value["$param"]]  # presence checked before the run starts
        return {k: self.resolve(v) for k, v in value.items()}

    def _window(self, desc: dict[str, Any]) -> int:
        session = self.resolve(desc["session"])
        for pool in (self.windows, None):
            if pool is None:
                listed = _call(self.tools, "list_windows", {"session_id": session})
                pool = [{**w, "session": session} for w in (listed.get("data") or {}).get("windows") or []]
            same = [w for w in pool if w["session"] == session and w.get("class") == desc["class"]]
            exact = [w for w in same if norm(w.get("title")) == norm(desc["title"])]
            if exact or len(same) == 1:  # shortcut: unique class match tolerates a changed title
                return (exact or same)[-1]["hwnd"]
        raise _Resolve("recorded window not found", window_class=desc["class"], title=desc["title"])

    def win(self, recorded: str | None) -> str:
        """The run's own window for a recorded window name, so parallel runs never share a page."""
        return self.shared or f"{self.prefix}{recorded or 'main'}"

    @property
    def prefix(self) -> str:
        return self.shared or f"r{self.tag}-"

    def mark(self, steps: list[Any], index: int, args: dict[str, Any]) -> None:
        """Before the first action ahead of a copy step: what is there now, so an old answer is never copied as the new."""
        spec = steps[index]
        copy = next((s for s in steps[index + 1:] if s.action == "browser_copy_text"
                     and self.win(s.inputs.get("window")) == args.get("window")), None)
        if copy is None:
            return
        if spec.action == "browser_navigate":
            self.marks.pop(copy.step_key, None)  # a fresh page: whatever it shows counts
        elif copy.step_key not in self.marks and (spec.action in _ACTS or args.get("submit")):
            where = self.resolve(copy.inputs["where"])
            state = self.tools["page_state"](args["window"], where)
            self.marks[copy.step_key] = (where, state and state["mark"])

    def _element(self, desc: dict[str, Any]) -> str:
        target = self.resolve(desc["target"])
        if target.get("surface") == "browser":
            target = {**target, "window": self.win(target.get("window"))}
        if "name" in desc:  # the element is a param: the one of that name in the same place
            name = str(self.resolve(desc["name"]))
            desc = {**desc, "keyword": name, "path": LEAF_NAME.sub(lambda _m: f'"{name}"', desc["path"])}
        want, end = norm(desc["path"]), time.monotonic() + replay_settings().element_wait_s
        hidden = "{{" in want.rsplit(" > ", 1)[-1]  # its own name was hidden: others may look the same
        marked = hidden and "mark" in desc
        browser, nth = target.get("surface") == "browser", desc.get("nth")

        def same_place(m: dict[str, Any]) -> bool:  # the first may gain or lose others behind it; any later one needs the same number
            now = m.get("nth") or "1 of 1"
            return now == nth or (nth.startswith("1 of ") and now.startswith("1 of "))
        while True:
            matches, page, more = [], 1, True
            while more:
                data = _call(self.tools, "find_elements", {"target": target, "keywords": [desc["keyword"]], "page": page}).get("data") or {}
                matches += [m for r in data.get("results") or [] for m in r["matches"]]
                more, page = (hidden or nth) and data.get("more"), page + 1
            seen = [(m, {norm(m["path"]), norm(shown(m["path"]))}) for m in matches]  # what is hidden differs between processes
            there = [m for m in matches if name_mark(m["path"]) == desc["mark"]] if marked else \
                    [m for m, paths in seen if want in paths] or \
                    [m for m, paths in seen if " > " in want and want.split(" > ", 1)[1] in {p.split(" > ", 1)[-1] for p in paths}]  # another page title
            hit = [m for m in there if same_place(m)] if nth and there else there or \
                  [m for m, paths in seen if want.rsplit(" > ", 1)[-1] in {p.rsplit(" > ", 1)[-1] for p in paths}] or \
                  [m for m in matches if not LEAF_NAME.search(want) and "type" in m["actions"]  # recorded before labels counted
                   and norm(m["path"]).rsplit(" > ", 1)[-1].split(' "')[0] == want.rsplit(" > ", 1)[-1]]
            if hit or not browser or time.monotonic() >= end:
                break
            time.sleep(0.2)  # a page can show it a moment later
        words = [w for w in desc["keyword"].split() if len(w) >= 3]
        if not matches and len(words) > 1:  # renamed: offer elements sharing a word as repair candidates
            found = _call(self.tools, "find_elements", {"target": target, "keywords": words})
            matches = [m for r in (found.get("data") or {}).get("results") or [] for m in r["matches"]]
        if there and not hit:
            raise _Resolve(f"it was number {nth} that look the same, and now there are others; not guessing which", target, there[0]["ref"],
                           keyword=desc["keyword"], path=desc["path"], candidates=[m["path"] for m in there])
        if browser and not there and len({m["path"] for m in hit}) > 1:
            raise _Resolve("not where it was recorded, and several of that name are elsewhere; not guessing which", target, hit[0]["ref"],
                           keyword=desc["keyword"], path=desc["path"], candidates=[m["path"] for m in hit])
        if not hit:  # shortcut: page 1 only; elements beyond the first page are reported missing
            raise _Resolve("recorded element not found", target,
                           self.last_ref.get(target_key(target)) or (matches[0]["ref"] if matches else None),
                           keyword=desc["keyword"], path=desc["path"], candidates=[m["path"] for m in matches])
        if browser and len({m["ref"] for m in hit}) > 1 and not nth and not LEAF_NAME.search(want):
            raise _Resolve("several elements without a name fit the recorded one; not guessing which", target, hit[0]["ref"],
                           keyword=desc["keyword"], path=desc["path"], candidates=[m["path"] for m in hit])
        if hidden and not marked and len({m["ref"] for m in hit}) > 1:
            raise _Resolve("several elements whose names Chopper hides fit the recorded one; not guessing which", target, hit[0]["ref"],
                           keyword=desc["keyword"], path=desc["path"], candidates=[m["path"] for m in hit])
        self.last_ref[target_key(target)] = hit[0]["ref"]
        return hit[0]["ref"]

    def after(self, action: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        data = result.get("data") or {}
        for w in data.get("windows") or []:
            self.windows.append({**w, "session": args.get("session_id")})
        if action == "end_session":
            self.ended.add(args["session_id"])
        if "window" in args:
            if action == "browser_close":
                self.browser_windows.discard(args["window"])
            elif args["window"] != self.shared:
                self.browser_windows.add(args["window"])

    def cleanup(self, done: bool = False) -> list[dict[str, Any]]:
        close = "close_done" if done and usertasks.current_batch() else "browser_close"
        out = [_call(self.tools, "end_session", {"session_id": s})
               for s in self.sessions.values() if s not in self.ended]
        out += [_call(self.tools, close, {"window": w}) for w in sorted(self.browser_windows)]
        return [{"ok": r["ok"], "error": r.get("error")} for r in out]


_PLACE = threading.local()


@contextmanager
def place(places: threading.Semaphore):
    """One of the places a batch has for runs that work at the same time."""
    with places:
        _PLACE.held = places
        try:
            yield
        finally:
            _PLACE.held = None


def _await_user(result: dict[str, Any], lend: bool = False) -> dict[str, Any]:
    """A step that needs approval asked the user: wait for the decision; approved = Chopper already did the action.
    lend: the run's place goes to the batch's next one meanwhile."""
    task_id = ((result.get("error") or {}).get("details") or {}).get("task_id")
    if not task_id:
        return result
    places = getattr(_PLACE, "held", None) if lend else None
    if places is None:
        return _decided(task_id)
    places.release()
    try:
        return _decided(task_id)
    finally:
        places.acquire()


def _decided(task_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + guard_settings().approve_timeout_s
    while True:
        seen = usertasks.changed().n
        task = usertasks.get(task_id)
        if time.monotonic() >= deadline and not (task and task.state == "running"):
            break
        if task and task.state in usertasks.FINAL:
            usertasks.update(task_id, seen=True)
            if task.state == "approved":
                return task.result or ok({})
            why = "the screen changed before the user approved" if task.state == "lapsed" else f"the user {task.state}"
            return err(Code.APPROVAL, f"{why} this step: {task.reason}", {"task_id": task_id,
                                                                                        "state": task.state})
        usertasks.changed().wait(seen, min(max(0.5, deadline - time.monotonic()), tasks_settings().recheck_s))
    usertasks.cancel(task_id)
    return err(Code.APPROVAL, "no approval in time; the run stopped safely", {"task_id": task_id})


def replay(slug: str, store: ChopStore, tools: Tools, version_id: str | None = None, agent: str | None = None,
           params: dict[str, Any] | None = None, window: str | None = None) -> dict[str, Any]:
    """Replay the latest verified version, or version_id (a repair draft) when given. window: the caller's browser
    window, left open; a window already on the Chop's site keeps its page (the first page load is skipped)."""
    view = store.version(version_id) if version_id else store.latest_verified(slug)
    if view is None:
        return err(Code.NOT_FOUND, f"no verified version of chop {slug!r}")
    view = replace(view, steps=[replace(s, inputs=portable(s.inputs)) for s in view.steps])  # recorded before portable()
    params = params or {}
    needed = param_names([s.inputs for s in view.steps])
    if needed != set(params):
        return err(Code.POLICY, "params must match the Chop's params exactly; nothing was run",
                   {"needed": sorted(needed), "missing": sorted(needed - set(params)),
                    "unknown": sorted(set(params) - needed)}, resolved_by="replay_precheck")
    unknown = get_redactor().pmap.unknown_placeholders(json.dumps([[s.inputs for s in view.steps], params]))
    if unknown:  # shortcut: placeholders only resolve in the server process that issued them; upgrade with $vault refs (B9)
        return err(Code.POLICY, "recorded inputs hold placeholders this server never issued; nothing was run",
                   {"placeholders": sorted(set(unknown))}, resolved_by="replay_precheck")

    if missing := sorted({s.action for s in view.steps} - set(tools)):
        return err(Code.POLICY, "this Chop uses desktop apps, which works on Windows only for now; nothing was run",
                   {"not_available_here": missing}, resolved_by="replay_precheck")

    if window is not None and len(browser_windows(view.steps)) != 1:
        return err(Code.POLICY, "window works only for a Chop that uses one browser window; nothing was run")

    refused = _check_uncertain(slug, store)
    if refused:
        return refused

    for run_id in [r for r, held in list(HELD.items()) if window and held.run.shared == window]:
        release(store, run_id)
    with _LOCK:  # every run gets its own browser windows (Run.win), so browser Chops run in parallel too
        if window and any(live.window == window for live in RUNNING.values()):
            return err(Code.POLICY, f"another replay is running in window {window!r}; nothing was run")
        run_id = store.start_run(view.version_id, agent=agent, params=params or None)
        cancel = _register(run_id, window)
    store.set_run_state(run_id, "running")
    with _running(run_id):
        return _execute(store, _Run(tools, params, window), run_id, slug, view, 0, cancel)


def _check_uncertain(slug: str, store: ChopStore) -> dict[str, Any] | None:
    """An earlier run stopped inside a sending step: the user checks and approves before this Chop runs again (D34)."""
    with _DOUBT_LOCK:  # replay_many of one Chop: one question, the other runs see it cleared
        store.fail_orphaned_runs()  # another Chopper process may have died inside a step since this store opened
        doubt = store.uncertain(slug)
        if not doubt:
            return None
        steps = ", ".join(f"{d['step_key']} ({d['action']})" for d in doubt)
        reason = (f"the last run of {slug} stopped during {steps}; it may or may not have gone through. "
                  "Check, then Approve to run it again, or Reject")

        def approve(task: usertasks.UserTask) -> dict[str, Any]:
            store.clear_uncertain([d["result_id"] for d in doubt], f"the user approved a new run ({task.id})")
            store.audit("uncertain_cleared", {"slug": slug, "steps": steps, "task_id": task.id})
            return ok({})
        task = usertasks.create("approve", f"agent:{os.getpid()}", reason,
                                {"approve": approve, "reject": lambda t: {"ok": True}},
                                detail={"chop": slug, "uncertain steps": steps,
                                        "runs": sorted({d["run_id"] for d in doubt})}, batch=usertasks.current_batch())
        out = _await_user(err(Code.APPROVAL, reason, {"task_id": task.id}))
    if out.get("ok"):
        return None
    return err(Code.APPROVAL, "not run: " + out["error"]["message"], {"task_id": task.id, "uncertain": doubt},
               resolved_by="uncertain_step_check")


@dataclass
class _Held:
    run: _Run
    run_id: str
    slug: str
    view: Any
    index: int
    state: str | None
    until: float


@dataclass
class _Live:
    cancel: threading.Event
    window: str | None = None


_LOCK = threading.Lock()
RUNNING: dict[str, _Live] = {}  # run_id -> its cancel flag; one entry per replay executing now
HELD: dict[str, _Held] = {}  # run_id -> a failed run kept open for a repair to resume


def _register(run_id: str, window: str | None = None) -> threading.Event:
    RUNNING[run_id] = _Live(threading.Event(), window)
    return RUNNING[run_id].cancel


@contextmanager
def _running(run_id: str):
    try:
        yield
    finally:
        with _LOCK:
            RUNNING.pop(run_id, None)


def cancel(store: ChopStore, run_id: str | None = None) -> dict[str, Any]:
    """Stop a running replay before its next step (all of them when run_id is None), or drop a held failed run."""
    with _LOCK:
        running = list(RUNNING) if run_id is None else [run_id] if run_id in RUNNING else []
        for r in running:
            RUNNING[r].cancel.set()
    if running:
        return ok({"cancel_requested": running})
    if run_id in HELD:
        return ok({"released": run_id, "cleanup": release(store, run_id)})
    return err(Code.NOT_FOUND, f"no running or held replay {run_id!r}" if run_id else "no replay is running")


def release(store: ChopStore, run_id: str) -> list[dict[str, Any]]:
    """End a held run: clean up what it opened and mark it failed."""
    with _LOCK:
        held = HELD.pop(run_id, None)
    if held is None:
        return []
    store.set_run_state(held.run_id, "failed")
    return held.run.cleanup()


def expire(store: ChopStore) -> None:
    """Release held runs whose hold time is over. Called before every tool call."""
    now = time.monotonic()  # shortcut: checked on tool calls, so an idle agent keeps them open until the server exits
    for run_id in [r for r, held in list(HELD.items()) if now > held.until]:
        release(store, run_id)


def _state(run: _Run) -> str | None:
    """Hash of every live session's windows and the browser page, values included (DB.md D20)."""
    live = [s for s in run.sessions.values() if s not in run.ended]
    try:
        return _call(run.tools, "state_hash", {"session_ids": live, "browser_windows": sorted(run.browser_windows | ({run.shared} if run.shared else set()))})
    except ChopperError:
        return None


def resumable(run_id: str, steps: list[Any], store: ChopStore) -> str | None:
    """None if the held run can continue with these steps, else why not. A changed screen releases the run."""
    expire(store)
    held = HELD.get(run_id)
    if held is None:
        return "the failed run is no longer held open"
    if steps[:held.index] != held.view.steps[:held.index]:
        return "a change touches a step before the failed one"
    state = _state(held.run)
    if state is None or state != held.state:
        release(store, run_id)
        return "the screen changed while the run waited"
    return None


def resume(held_run_id: str, view: Any, store: ChopStore, agent: str | None) -> dict[str, Any]:
    """Continue a held run with a patched version from its failed step; call after resumable() returned None."""
    held = HELD[held_run_id]
    with _LOCK:
        HELD.pop(held_run_id, None)
        run_id = store.start_run(view.version_id, agent=agent, params=held.run.params or None)
        cancel = _register(run_id, held.run.shared)
    store.set_run_state(held.run_id, "failed")
    store.set_run_state(run_id, "running")
    for step_id in view.step_ids[:held.index]:
        store.record_step_result(run_id, step_id, "skipped")
    store.audit("repair_resume", {"from_run": held.run_id, "step_key": view.steps[held.index].step_key}, run_id)
    with _running(run_id):
        return _execute(store, held.run, run_id, held.slug, view, held.index, cancel)


def _note_screens(run_id: str, run: _Run) -> None:
    """Which screens this run uses, so the Chopper app can link its strip to them (a resume keeps the held run's)."""
    try:
        RUN_SCREENS_DIR.mkdir(parents=True, exist_ok=True)
        (RUN_SCREENS_DIR / f"{run_id}.json").write_text(
            json.dumps({"desktops": run.desktops, "browser_prefix": run.prefix}))
    except OSError:
        pass  # display only; never fail a replay over it


def _skips(run: _Run, steps: list[Any]) -> set[int]:
    """In the caller's window: the closing step, and the first page load when the page is already on that site."""
    if not run.shared:
        return set()
    out = {i for i, s in enumerate(steps) if s.action == "browser_close"}
    first = next(i for i, s in enumerate(steps) if s.surface == "browser")
    state = run.tools["page_state"](run.shared)
    if state and steps[first].action == "browser_navigate" and \
            urlparse(run.resolve(steps[first].inputs["url"])).netloc == urlparse(state["url"]).netloc:
        out.add(first)
    return out


def _execute(store: ChopStore, run: _Run, *args: Any) -> dict[str, Any]:
    token = clips.use(run.clips, run.folder)
    try:
        return _steps(store, run, *args)
    finally:
        clips.reset(token)


def _steps(store: ChopStore, run: _Run, run_id: str, slug: str, view: Any, start: int,
           cancel: threading.Event) -> dict[str, Any]:
    report, started, tools = [], time.perf_counter(), run.tools
    skips = _skips(run, view.steps)
    _note_screens(run_id, run)
    for index, (spec, step_id) in enumerate(zip(view.steps, view.step_ids)):
        if index < start:
            continue
        if cancel.is_set():
            store.set_run_state(run_id, "cancelled")
            return ok({"run_id": run_id, "state": "cancelled", "steps": report, "cleanup": run.cleanup()})
        if index in skips:
            store.record_step_result(run_id, step_id, "skipped")
            report.append({"step_key": spec.step_key, "action": spec.action, "ok": True, "skipped": True})
            continue
        t0, failed_at = time.perf_counter(), None
        store.record_step_result(run_id, step_id, "started")  # a crash from here on leaves it uncertain (D34)
        try:
            args = run.resolve(spec.inputs)
            if spec.surface == "browser" and "window" in inspect.signature(tools[spec.action]).parameters:
                args["window"] = run.win(args.get("window"))
            if spec.action == "browser_navigate":
                args["second_window_reason"] = "a replay"  # a run keeps its own windows, also several on one site
                run.mark(view.steps, index, args)
                where, mark = run.marks.get(spec.step_key, (None, None))
                if mark and where == args.get("where"):
                    args["changed_from"] = mark
            done = "close_done" if spec.action == "browser_close" and usertasks.current_batch() else spec.action
            result = _await_user(_call(tools, done, args), lend=not run.sessions)  # a hidden desktop per waiting run is too much
        except _Resolve as exc:
            args, result, failed_at = None, err(Code.REPLAY, str(exc), exc.details), (exc.target, exc.anchor)
        except ChopperError as exc:
            args, result = None, err(exc.code, exc.message, exc.details)
        if result.get("ok") and args and spec.surface == "browser":
            if spec.action == "browser_type":
                run.emptied.pop(args["ref"], None)
            if gone := (result.get("data") or {}).get("emptied"):
                run.emptied[gone["ref"]] = gone["field"]
        if result.get("ok") and run.emptied and (index + 1 == len(view.steps) or view.steps[index + 1].action == "browser_close"):
            result = err(Code.REPLAY, f"the page emptied {', '.join(run.emptied.values())} after it was typed: it probably takes only its own suggestions")
        ms = int((time.perf_counter() - t0) * 1000)
        passed = bool(result.get("ok"))
        report.append({"step_key": spec.step_key, "action": spec.action, "ok": passed, "duration_ms": ms})
        if passed:
            if spec.action == "browser_read_text":  # the read is the point of the step; already redacted
                report[-1]["text"] = result["data"]["text"]
            elif spec.action == "browser_copy_text":
                run.copied[args["name"]] = {k: result["data"][k] for k in ("text", "chars", "truncated")}
            elif spec.action == "run_command" and args.get("keep_as"):
                text, cap = result["data"]["stdout"], browser_settings().read_max_chars
                run.copied[args["keep_as"]] = {"text": text[:cap], "chars": len(text), "truncated": len(text) > cap}
                if args.get("data"):
                    run.ran[spec.step_key] = contract.note(args, run.clips, run.folder)
            elif spec.action == "save_text":
                report[-1]["file"] = result["data"]["name"]
            elif spec.action in ("web_search", "wikipedia"):
                report[-1]["result"] = result["data"]
            store.record_step_result(run_id, step_id, "passed", ms, evidence=result.get("evidence"))
            run.after(spec.action, args, result)
            if spec.action == "start_session":
                run.sessions[spec_bind(view, spec)] = result["data"]["session_id"]
                if result["data"].get("isolated"):
                    run.desktops.append(result["data"]["desktop"])
                    _note_screens(run_id, run)
            continue
        target, anchor = failed_at or _target(spec, args, run)
        context, shots = _context(run, target, anchor, spec.step_key)
        evidence = list(result.get("evidence") or []) + shots
        bundle = _bundle(run_id, slug, view.version, spec, result, evidence, context)
        unsure = not spec.idempotent and (result.get("error") or {}).get("code") in UNCERTAIN_CODES
        store.record_step_result(run_id, step_id, "uncertain" if unsure else "failed", ms, error=result.get("error"),
                                 evidence=evidence + [bundle])
        details = {"run_id": run_id, "failed_step": spec.step_key, "step_error": result.get("error"),
                   "steps": report, "bundle": bundle}
        if unsure:
            details["uncertain"] = ("this step may or may not have happened; tell the user to check. The next replay "
                                    "of this Chop asks the user first")
        hold_s = repair_settings().hold_s
        if hold_s > 0 and not unsure:  # keep sessions and browser open so a repair can continue here instead of starting over
            store.set_run_state(run_id, "waiting")
            with _LOCK:
                HELD[run_id] = _Held(run, run_id, slug, view, index, _state(run), time.monotonic() + hold_s)
            details["held_for_repair_s"] = hold_s
        else:
            store.set_run_state(run_id, "failed")
            details["cleanup"] = run.cleanup()
        return err(Code.REPLAY, f"step {spec.step_key} ({spec.action}) failed; run stopped safely", details,
                   evidence=evidence + [bundle], run_id=run_id, step_id=spec.step_key)
    store.set_run_state(run_id, "completed")
    try:
        contract.finished(store, view, run.ran)
    except Exception:
        log.exception("side by side test")  # the run itself is done; the Chop stays one at a time
    if usertasks.current_batch() is None:  # parallel runs would overwrite each other's names
        clips.publish(run.clips)
    return ok({"run_id": run_id, "slug": slug, "version": view.version, "state": "completed",
               "model_calls": 0, "resumed_from": view.steps[start].step_key if start else None,
               "steps": report, "copied": run.copied, "folder": str(run.folder) if run.folder.is_dir() else None, "window": run.shared, "cleanup": run.cleanup(done=True)},
              duration_ms=int((time.perf_counter() - started) * 1000), run_id=run_id)


def spec_bind(view: Any, spec: Any) -> str:
    """Binding name of a start_session step: sessions are numbered in recording order."""
    starts = [s.step_key for s in view.steps if s.action == "start_session"]
    return f"s{starts.index(spec.step_key) + 1}"


def _target(spec: Any, args: dict[str, Any] | None, run: _Run) -> tuple[dict[str, Any] | None, str | None]:
    """Discovery target of a step whose inputs resolved, plus the last element re-found on it."""
    if spec.surface == "browser":
        target = {"surface": "browser", "window": (args or {}).get("window") or run.win(None)}
    elif args and isinstance(args.get("hwnd"), int) and args.get("session_id"):
        target = {"surface": "desktop", "session_id": args["session_id"], "hwnd": args["hwnd"]}
    else:
        return None, None
    return target, run.last_ref.get(target_key(target))


def _context(run: _Run, target: dict[str, Any] | None, anchor: str | None,
             step_key: str) -> tuple[dict[str, Any], list[str]]:
    """Live state at the failure, taken before cleanup: tree size, elements near the anchor, screenshot."""
    if target is None:
        return {}, []

    def grab(name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return _call(run.tools, name, args)
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)

    def brief(out: dict[str, Any]) -> dict[str, Any]:
        return out["data"] if out.get("ok") else {"error": out.get("error")}

    context: dict[str, Any] = {"target": target, "ui": brief(grab("get_ui_tree", {"target": target}))}
    if anchor:
        context["near"] = {"anchor": anchor, **brief(grab("find_near", {"target": target, "ref": anchor}))}
    if target["surface"] != "desktop":
        return context, []
    shot = grab("screenshot", {"session_id": target["session_id"], "hwnd": target["hwnd"],
                               "name": f"replay_failed_{step_key}.png"})
    return context, list(shot.get("evidence") or []) if shot.get("ok") else []


def _bundle(run_id: str, slug: str, version: int, spec: Any, result: dict[str, Any], evidence: list[str],
            context: dict[str, Any]) -> str:
    """Failure evidence for the repair loop. Inputs hold markers/placeholders only, never values."""
    path = ARTIFACTS_DIR / f"replay_{run_id}" / "failure.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"run_id": run_id, "chop": slug, "version": version, "step_key": spec.step_key,
                                "action": spec.action, "inputs": spec.inputs, "error": result.get("error"),
                                "evidence": evidence, **context}, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return str(path)
