"""Recorder: turns successful tool calls into Chop steps (DB.md D17).

Run-specific identities are replaced by markers so a later run can re-resolve them:
  {"$bind": "s1"}                                   a session id made by an earlier start_session step
  {"$window": {"session", "class", "title"}}        an hwnd, re-found by class + title
  {"$element": {"target", "keyword", "path"}}       a ref, re-found with find_elements + path
                                                    + "name": {"$param"} when its name is a param's example value
                                                    + "mark" when its name was hidden (see portable)
                                                    + "nth": "2 of 3" when others on the page look the same
  {"$param": "name"}                                an input equal to a param's example value, given at replay
  "{{chopper:home}}" inside a text                  this user's home folder: its name is hidden, and differs on another PC
"""
from __future__ import annotations

import hmac
import re
import secrets
import threading
from pathlib import Path
from typing import Any

from ..core.discovery import engine
from ..core.paths import DATA_DIR
from ..core.redaction import get_redactor
from ..core.redaction.boundary import redact_value
from ..core.settings import replay_settings
from ..db.store import ChopStore, StepSpec
from . import contract

SURFACE = {
    **dict.fromkeys(("start_session", "end_session", "launch_app", "list_windows", "select_item", "screenshot",
                     "set_value", "invoke", "post_text", "post_stroke", "set_control_text", "toggle_control", "click",
                     "type_keys", "wait_for_element", "close_window"), "desktop"),
    **dict.fromkeys(("browser_navigate", "browser_click", "browser_type", "browser_press_key", "browser_close",
                     "browser_read_text", "web_search", "wikipedia", "browser_upload", "browser_select_option",
                     "browser_check", "browser_wait", "browser_copy_text"),
                    "browser"),
    **dict.fromkeys(("run_command", "wait_for_file", "save_text"), "terminal"),
}
IDEMPOTENT = frozenset({"list_windows", "screenshot", "set_value", "set_control_text", "wait_for_element",
                        "browser_navigate", "browser_type", "browser_read_text", "web_search", "wikipedia",
                        "browser_select_option", "browser_check", "browser_wait",
                        "wait_for_file", "browser_copy_text", "save_text"})
# work a Chop cannot repeat: a job that used one of these is not offered as a Chop
NOT_A_STEP = frozenset({"replay", "replay_many", "run_pack", "continue_pack", "repair_apply", "make_document", "make_resume",
                        "start_worker"})
_PLACEHOLDER = re.compile(r"\{\{([A-Z_]+?)_\d+\}\}")


LEAF_NAME = re.compile(r'"([^"]*)"$')  # the element's own name, last in its path


def norm(text: str | None) -> str:
    """Placeholder numbers depend on issue order, so compare {{TYPE_n}} as {{TYPE}}."""
    return _PLACEHOLDER.sub(r"{{\1}}", text or "").strip().casefold()


def param_names(value: Any) -> set[str]:
    if isinstance(value, dict):
        return {value["$param"]} if "$param" in value else set().union(*map(param_names, value.values()))
    return set().union(*map(param_names, value)) if isinstance(value, list) else set()


def _params_in(value: Any, names: dict[str, str]) -> Any:
    """Every whole argument equal to a param's example value becomes that param; markers stay as they are."""
    if isinstance(value, dict):
        el = value.get("$element")
        if el and (leaf := LEAF_NAME.search(el["path"])) and leaf[1] in names:  # a choice button: another value, another button
            return {"$element": {**el, "name": {"$param": names[leaf[1]]}}}
        return value if any(k.startswith("$") for k in value) else {k: _params_in(v, names) for k, v in value.items()}
    if isinstance(value, list):
        return [_params_in(v, names) for v in value]
    # shortcut: whole-value match only, no templates inside text
    return {"$param": names[value]} if isinstance(value, str) and value in names else value


_HIDDEN = re.compile(r"\{\{[A-Z_]+_\d+(?:\.(?:first|last))?\}\}")


def ask_for_hidden(inputs: dict[str, Any], asked: dict[str, str], taken: set[str]) -> dict[str, Any]:
    """A value the privacy filter hid is known to this process only: it becomes an input, named after its field.
    asked: value -> input name, one input for the same value everywhere."""
    el = (inputs.get("ref") or {}).get("$element") if isinstance(inputs.get("ref"), dict) else None
    leaf = LEAF_NAME.search(el["path"]) if el else None
    field = _slug(re.sub(r"\{\{.*?\}\}", "", leaf[1])) if leaf else ""

    def go(value: Any, key: str) -> Any:
        if isinstance(value, dict):
            return value if any(k.startswith("$") for k in value) else {k: go(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [go(v, key) for v in value]
        if not isinstance(value, str) or not _HIDDEN.search(value):
            return value
        if value not in asked:
            base = name = field or _slug(key) or "value"
            n = 1
            while name in taken:
                n += 1
                name = f"{base}_{n}"
            asked[value] = name
            taken.add(name)
        return {"$param": asked[value]}
    return go(inputs, "")


def _slug(text: str) -> str:
    return re.sub(r"\W+", "_", text.casefold()).strip("_")


def check_params(params: dict[str, str] | None) -> dict[str, str]:
    values = list((params or {}).values())
    if any(not v for v in values) or len(set(values)) != len(values):
        raise ValueError("param example values must be non-empty and distinct")
    return dict(params or {})


def save_steps(store: ChopStore, slug: str, title: str, directions: str, steps: list[StepSpec]) -> int | None:
    """A new verified version: every step already passed its postcondition. Returns its number."""
    chop_id = store.chop_id(slug) or store.create_chop(slug, title)
    if directions.strip():
        store.set_directions(slug, directions)
    parent = store.latest_verified(slug)
    store.set_version_status(store.add_version(chop_id, steps, "recorder", parent.version_id if parent else None), "verified")
    latest = store.latest_verified(slug)
    return latest.version if latest else None


def target_key(target: dict[str, Any]) -> str:
    if target.get("surface") == "desktop":
        return f"{target.get('session_id')}:{target.get('hwnd')}"
    return f"browser:{target.get('window') or 'main'}"


def shown(path: str) -> str:
    """The path with the names this process hid; only for comparing, never returned or stored."""
    return get_redactor().pmap.resolve(path)


def _name_key() -> bytes:
    file = DATA_DIR / "names.key"
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(f".{secrets.token_hex(4)}.tmp")
        tmp.write_bytes(secrets.token_bytes(32))
        try:
            tmp.rename(file)
        except FileExistsError:  # another process was first
            tmp.unlink()
    return file.read_bytes()


def name_mark(path: str) -> str | None:
    """A fingerprint of a hidden element's own name, made with this PC's key: tells two hidden names apart without storing them."""
    leaf = shown(path).rsplit(" > ", 1)[-1]
    return None if _PLACEHOLDER.search(leaf) else hmac.new(_name_key(), norm(leaf).encode(), "sha256").hexdigest()[:24]


HOME = "{{chopper:home}}"


def _home_marked(text: str) -> str:
    home = str(Path.home())
    if Path.home().parent.name.casefold() not in text.casefold():
        return text
    for h in {home, home.replace("\\", "/")}:
        text = re.sub(re.escape(get_redactor().redact(h) or h) + r"(?![^\\/\s'\"])", lambda _: HOME, text, flags=re.IGNORECASE)
    return text


def at_home(text: str) -> str:
    return text.replace(HOME, str(Path.home()))


def portable(value: Any) -> Any:
    """Only the process that hid a name knows its number: keep {{TYPE}} and the name's mark, and look for the element by its kind."""
    if isinstance(value, list):
        return [portable(v) for v in value]
    if isinstance(value, str):
        return _home_marked(value)
    if not isinstance(value, dict):
        return value
    out = {k: portable(v) for k, v in value.items()}
    if (el := out.get("$element")) and _PLACEHOLDER.search(f"{el['keyword']} {el['path']}"):
        path = _PLACEHOLDER.sub(r"{{\1}}", el["path"])
        leaf = el["path"].rsplit(" > ", 1)[-1]
        out["$element"] = el = {**el, "path": path, "keyword": leaf.split(' "')[0] if _PLACEHOLDER.search(el["keyword"]) else el["keyword"]}
        if _PLACEHOLDER.search(leaf) and "name" not in el and (mark := name_mark(value["$element"]["path"])):
            el["mark"] = mark
    return out


def make_step(step_key: str, tool: str, inputs: dict[str, Any], requires_approval: bool = False) -> StepSpec:
    """A step from already marked and redacted inputs (recorder and repair)."""
    inputs = portable(inputs)
    return StepSpec(
        step_key=step_key, surface=SURFACE[tool], action=tool,
        target={k: inputs[k] for k in ("session_id", "hwnd") if k in inputs},
        inputs=inputs, idempotent=tool in IDEMPOTENT and not inputs.get("submit") and not inputs.get("append"),  # submit can send a form
        preconditions={"requires_approval": True} if requires_approval else None,
        postconditions={"ok": True},  # the tool's own readback/expect check, re-run on replay
    )


class Recorder:
    def __init__(self, always: bool = False) -> None:
        self._lock = threading.Lock()
        self._always = always  # the job log: notes every step without being started, up to job_max_steps
        self.active: dict[str, str] | None = None
        self._reset()

    def _reset(self) -> None:
        self._steps: list[tuple[str, dict[str, Any], bool]] = []  # tool, marked inputs, was approved
        self._unsaveable = ""  # why this job cannot become a Chop
        self._sessions: dict[str, str] = {}
        self._windows: dict[int, dict[str, Any]] = {}
        self._refs: dict[tuple[str, str], dict[str, Any]] = {}
        self._params: dict[str, str] = {}  # param name -> example value

    def start(self, slug: str, title: str, params: dict[str, str] | None = None, directions: str = "") -> None:
        with self._lock:
            if self.active:
                raise ValueError(f"already recording {self.active['slug']!r}")
            params = check_params(params)
            self._reset()
            self._params = params
            self.active = {"slug": slug, "title": title, "directions": directions}

    def cancel(self) -> int:
        with self._lock:
            n, self.active = len(self._steps), None
            return n

    def stop(self, store: ChopStore) -> dict[str, Any]:
        with self._lock:
            if not self.active:
                raise ValueError("not recording")
            if not self._steps:
                raise ValueError("nothing recorded: no successful action tool calls")
            slug, title, directions, steps = *self.active.values(), self._specs(self._params)
            params, self.active = self._params, None
        hidden = sorted(param_names([s.inputs for s in steps]) - set(params))
        used = param_names([s.inputs for s in steps])
        return {"slug": slug, "version": save_steps(store, slug, title, directions, steps), "steps": len(steps),
                "actions": [s.action for s in steps], "params": sorted(used), "unused_params": sorted(set(params) - used),
                **({"hidden_inputs": hidden, "note": "these values are hidden from you, so they are not stored: every replay needs "
                    "them as params too (pass the placeholder you typed)"} if hidden else {})}

    def _specs(self, params: dict[str, str], leave_out: frozenset[str] = frozenset()) -> list[StepSpec]:
        names = {v: k for k, v in params.items()}
        kept = [s for i, s in enumerate(self._steps, 1) if f"s{i:03d}" not in leave_out]
        # a ref nobody can find again: a look at the page is dropped, an action makes the Chop useless
        kept = [s for s in kept if s[0] != "browser_read_text" or isinstance(s[1]["ref"], dict)]
        if lost := [tool for tool, inputs, _ in kept if tool.startswith("browser_") and isinstance(inputs.get("ref"), str)]:
            raise ValueError(f"{lost[0]} used a ref that a replay could not find again; cancel the recording and do it again with refs "
                             "from find_elements, find_near or get_ui_tree")
        if problem := contract.broken([(tool, inputs) for tool, inputs, _ in kept]):
            raise ValueError(f"this cannot be a Chop yet: {problem}. Do that part again, then leave the old step out")
        asked, taken = {}, set(params)
        return [make_step(f"s{i:03d}", tool, ask_for_hidden(portable(redact_value(_params_in(inputs, names))), asked, taken), approved)
                for i, (tool, inputs, approved) in enumerate(kept, 1)]

    def breaks_contract(self, tool: str, args: dict[str, Any]) -> str | None:
        """Would this call make the Chop being recorded break the contract between its steps?"""
        with self._lock:
            return contract.broken([(t, i) for t, i, _ in self._steps] + [(tool, args)]) if self.active else None

    # -- the job log (JOB) --
    def job(self) -> dict[str, Any]:
        """The job's steps so far, one short line each."""
        with self._lock:
            return {"steps": [{"key": f"s{i:03d}", "action": tool, "what": redact_value(what(inputs))}
                              for i, (tool, inputs, _) in enumerate(self._steps, 1)], "cannot_save": self._unsaveable}

    def job_specs(self, params: dict[str, str] | None, leave_out: list[str] | None) -> list[StepSpec]:
        params, out = check_params(params), frozenset(leave_out or ())
        with self._lock:
            if self._unsaveable:
                raise ValueError(self._unsaveable)
            unknown = out - {f"s{i:03d}" for i in range(1, len(self._steps) + 1)}
            if unknown:
                raise ValueError(f"no such steps: {', '.join(sorted(unknown))}; see job_steps")
            if any(self._steps[int(k[1:]) - 1][0] == "start_session" for k in out):
                raise ValueError("a start_session step cannot be left out: later steps count on it")
            steps = self._specs(params, out)
        if not steps:
            raise ValueError("this job has no steps a Chop could repeat")
        if unused := set(params) - param_names([s.inputs for s in steps]):
            raise ValueError(f"no step used the example value of: {', '.join(sorted(unused))}")
        return steps

    def forget(self) -> None:
        with self._lock:
            self._reset()

    def observe(self, tool: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        if self._always and tool in NOT_A_STEP:  # also when it failed: part of it may have run
            self._unsaveable = f"this job used {tool}, which a Chop cannot repeat"
        if not (self.active or self._always) or self._unsaveable or not result.get("ok"):
            return
        with self._lock:
            if self._always and len(self._steps) >= replay_settings().job_max_steps:
                self._unsaveable = f"this job has more than {replay_settings().job_max_steps} steps"
                return
            data = result.get("data") or {}
            self._remember(tool, args, data)
            if tool == "browser_copy_text":  # the text differs on every run: keep where it was, not the ref
                args = {"name": args["name"], "where": data["where"], "window": args.get("window") or "main"}
            if tool == "browser_navigate" and data.get("window"):  # the window really used
                args = {**args, "window": data["window"]}
            if tool in SURFACE:
                self._steps.append((tool, self._mark({k: v for k, v in args.items() if k not in ("approved", "second_window_reason")}, args),
                                    bool(args.get("approved"))))
            if tool == "start_session" and data.get("session_id"):
                self._sessions[data["session_id"]] = f"s{len(self._sessions) + 1}"

    def _remember(self, tool: str, args: dict[str, Any], data: dict[str, Any]) -> None:
        for w in data.get("windows") or [] if tool != "browser_windows" else []:  # those have no hwnd
            self._windows[w["hwnd"]] = {"session": args.get("session_id"), "class": w.get("class"),
                                        "title": w.get("title")}
        if tool == "find_elements":
            key = target_key(args["target"])
            for res in data.get("results") or []:
                for m in res["matches"]:
                    self._refs[(key, m["ref"])] = {"target": args["target"], "keyword": res["keyword"],
                                                   "path": m["path"], **({"nth": m["nth"]} if "nth" in m else {})}
        if tool == "find_near":
            for m in [data["target"], *data["near"]]:
                self._remember_ref(args["target"], m["ref"], m["path"], m.get("nth"))
        if tool == "get_ui_tree" and args["target"]["surface"] == "browser":  # a desktop's tree stays in its worker
            graph = engine.GRAPHS.get(target_key(args["target"]), {})
            for ref in (line.split()[0] for line in data.get("outline") or []):
                if ref in graph:
                    self._remember_ref(args["target"], ref, engine.shorten_labels(redact_value(engine.path_of(graph, ref))), engine.nth_of(graph, ref))

    def _remember_ref(self, target: dict[str, Any], ref: str, path: str, nth: str | None) -> None:
        leaf = path.rsplit(" > ", 1)[-1]
        name = LEAF_NAME.search(leaf)
        self._refs[(target_key(target), ref)] = {"target": target, "keyword": name[1] if name else leaf, "path": path,
                                                          **({"nth": nth} if nth else {})}

    def _mark(self, value: Any, args: dict[str, Any], key: str = "") -> Any:
        if isinstance(value, dict):
            return {k: self._mark(v, args, k) for k, v in value.items()}
        if isinstance(value, list):
            return [self._mark(v, args, key) for v in value]
        if key == "session_id" and value in self._sessions:
            return {"$bind": self._sessions[value]}
        if key == "hwnd" and value in self._windows:
            w = self._windows[value]
            return {"$window": {**w, "session": self._mark(w["session"], args, "session_id")}}
        if key == "ref":
            where = (self._ref_scope(args), value)
            hit = self._refs.get(where) or JOB._refs.get(where)  # found before the recording began
            if hit:
                return {"$element": {**hit, "target": self._mark(hit["target"], args)}}
        return value

    def _ref_scope(self, args: dict[str, Any]) -> str:
        if "target" in args:
            return target_key(args["target"])
        if "session_id" in args:
            return f"{args['session_id']}:{args.get('hwnd')}"
        return f"browser:{args.get('window') or 'main'}"


def what(inputs: dict[str, Any]) -> str:
    """One step's inputs in a few words: the element's own name, else the plain values."""
    parts = []
    for k, v in inputs.items():
        if k in ("session_id", "hwnd", "window", "target") or v in (None, "", [], {}):
            continue
        v = v.get("ref", v) if k == "query" and isinstance(v, dict) else v
        el = v.get("$element") if isinstance(v, dict) else None
        text = (f"<{el['name']['$param']}>" if el and "name" in el else str(el["path"]).rsplit(" > ", 1)[-1] if el else f"<{v['$param']}>" if isinstance(v, dict) and "$param" in v
                else " ".join([re.split(r"[\\/]", str(v[0]))[-1], *map(str, v[1:])]) if k == "argv"
                else ("ticked" if v else "unticked") if k == "checked" else v if isinstance(v, str) else "")
        if not text:
            continue
        parts.append(text if len(text) <= 80 else text[:79] + "…")
    return " · ".join(parts)


RECORDER = Recorder()
JOB = Recorder(always=True)  # everything since the last finish_job, so a finished job can still be saved


def observe(tool: str, args: dict[str, Any], result: dict[str, Any]) -> None:
    RECORDER.observe(tool, args, result)
    JOB.observe(tool, args, result)
