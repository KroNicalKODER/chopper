"""Task packs: per-domain inputs, sources to check first, tool order, extra guard words, a short playbook, and a
flow of recorded Chops (no model calls) with typed questions the agent answers (`ask`, answers cached per pack)."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..core import guard
from ..core.osys import WINDOWS
from ..core.paths import DATA_DIR, LOGS_DIR
from ..core.settings import packs_settings

BUILTIN = Path(__file__).with_name("builtin")
RunChop = Callable[[str, dict[str, str] | None], dict[str, Any]]


class Input(BaseModel):
    description: str
    required: bool = True
    default: str | None = None


class Source(BaseModel):
    name: str
    url: str
    use: str = ""


class Tools(BaseModel):
    prefer: list[str] = []
    avoid: list[str] = []


class Ask(BaseModel):
    id: str
    question: str
    give: dict[str, str] = {}  # label -> template; only these values reach the agent
    want: dict[str, Literal["str", "list", "bool"]]
    cache: bool = True  # same question with the same give values -> the stored answer, no model call


class When(BaseModel):
    value: str  # a template, e.g. "{last.text}" (the text the previous Chop read) or "{answers.x.ok}"
    equals: Any = None
    not_equals: Any = None
    contains: str | None = None
    empty: bool | None = None

    @model_validator(mode="after")
    def _one_test(self) -> When:
        if len(self.model_fields_set - {"value"}) != 1:
            raise ValueError("when needs exactly one of equals, not_equals, contains, empty")
        return self

    def holds(self, v: Any) -> bool:
        test = next(iter(self.model_fields_set - {"value"}))
        if test == "equals":
            return v == self.equals
        if test == "not_equals":
            return v != self.not_equals
        if test == "contains":
            return isinstance(v, (str, list)) and self.contains in v
        return (v in ("", None, [], {})) == self.empty


class Step(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    chop: str | None = None
    params: dict[str, str] = {}
    ask: Ask | None = None
    foreach: str | None = None  # a template resolving to a list, e.g. "{answers.jobs.links}"
    as_: str = Field("item", alias="as")
    when: When | None = None
    do: list[Step] = []

    @model_validator(mode="after")
    def _one_kind(self) -> Step:
        if sum(x is not None for x in (self.chop, self.ask, self.foreach, self.when)) != 1:
            raise ValueError("a flow step is exactly one of chop, ask, foreach, when")
        if (self.foreach or self.when) and not self.do:
            raise ValueError("foreach and when need steps in do")
        return self


class Pack(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,40}$")
    title: str
    description: str
    inputs: dict[str, Input] = {}
    sources: list[Source] = []
    tools: Tools = Tools()
    approve_words: list[str] = []  # extra guard words while this pack is open (tightens only)
    playbook: str = ""
    flow: list[Step] = []
    windows_only: bool = False

    def chops(self, steps: list[Step] | None = None) -> list[str]:
        out = []
        for s in self.flow if steps is None else steps:
            out += [s.chop] if s.chop else self.chops(s.do)
        return out


def load_all() -> dict[str, Pack]:
    packs: dict[str, Pack] = {}
    for d in (*packs_settings().dirs, BUILTIN):
        for f in sorted(Path(d).glob("*/pack.yaml")):
            p = Pack.model_validate(yaml.safe_load(f.read_text(encoding="utf-8")))
            if WINDOWS or not p.windows_only:
                packs.setdefault(p.name, p)
    return packs


def get(name: str) -> Pack:
    packs = load_all()
    if name not in packs:
        raise KeyError(f"no pack {name!r}; known: {sorted(packs)}")
    return packs[name]


def activate(pack: Pack) -> None:
    guard.EXTRA_WORDS.update(w.casefold() for w in pack.approve_words)


# -- templates: "{inputs.x}", "{answers.<ask id>.<field>}", "{item}" / "{item.field}" -----------------------------

_REF = re.compile(r"\{([A-Za-z_][\w.]*)\}")


def _lookup(path: str, ctx: dict[str, Any]) -> Any:
    cur: Any = ctx
    for part in path.split("."):
        if not (isinstance(cur, dict) and part in cur):
            raise _Stop(f"template {{{path}}} has no value here")
        cur = cur[part]
    return cur


def resolve(template: str, ctx: dict[str, Any]) -> Any:
    if m := _REF.fullmatch(template):
        return _lookup(m.group(1), ctx)
    return _REF.sub(lambda m: str(_lookup(m.group(1), ctx)), template)


def check_answer(answer: Any, want: dict[str, str]) -> str | None:
    if not isinstance(answer, dict) or set(answer) != set(want):
        return f"answer must be an object with exactly these fields: {want}"
    types = {"str": str, "list": list, "bool": bool}
    bad = [k for k, t in want.items() if not isinstance(answer[k], types[t])]
    return f"wrong type for {bad}; expected {want}" if bad else None


# -- answer cache ---------------------------------------------------------------------------------------------------

_CACHE_LOCK = threading.Lock()


def _cache_file(pack: str) -> Path:
    return Path(packs_settings().answers_dir or DATA_DIR / "packs") / pack / "answers.json"


def _key(ask: Ask, give: dict[str, Any]) -> str:
    return ask.id + ":" + hashlib.sha256(json.dumps(give, sort_keys=True).encode()).hexdigest()[:16]


def cached(pack: str, key: str) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        f = _cache_file(pack)
        return json.loads(f.read_text(encoding="utf-8")).get(key) if f.exists() else None


def store_answer(pack: str, key: str, answer: dict[str, Any]) -> None:
    # shortcut: an answer holding a placeholder only resolves in the server process that issued it (D17 limit, B9)
    with _CACHE_LOCK:
        f = _cache_file(pack)
        f.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        data[key] = answer
        f.write_text(json.dumps(data, indent=1), encoding="utf-8")


# -- runs -----------------------------------------------------------------------------------------------------------

class _Stop(Exception):
    pass


def _outputs(res: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (res.get("data") or {}).get("steps", []) if "text" in s or "result" in s]


def _exec(pack: str, steps: list[Step], ctx: dict[str, Any], run_chop: RunChop) -> Iterator[dict[str, Any]]:
    for step in steps:
        if step.chop:
            params = {k: str(resolve(v, ctx)) for k, v in step.params.items()}
            while True:
                res = run_chop(step.chop, params or None)
                if res.get("ok"):
                    out = _outputs(res)
                    ctx["results"].append({"chop": step.chop, "params": params, "outputs": out})
                    texts = [o["text"] for o in out if "text" in o]
                    ctx["last"].update(chop=step.chop, text=texts[-1] if texts else "", texts=texts)
                    break
                reply = yield {"kind": "failed", "chop": step.chop, "params": params, "error": res.get("error")}
                if reply != "retry":
                    raise _Stop(f"stopped at the failed Chop {step.chop!r}")
        elif step.ask:
            ask = step.ask
            give = {k: resolve(v, ctx) for k, v in ask.give.items()}
            key = _key(ask, give)
            answer = cached(pack, key) if ask.cache else None
            if answer is None:
                answer = yield {"kind": "ask", "id": ask.id, "question": ask.question, "give": give, "want": ask.want}
                if ask.cache:
                    store_answer(pack, key, answer)
            ctx["answers"][ask.id] = answer
        elif step.when:
            if step.when.holds(resolve(step.when.value, ctx)):
                yield from _exec(pack, step.do, ctx, run_chop)
        else:
            items = resolve(step.foreach, ctx)
            if not isinstance(items, list):
                raise _Stop(f"foreach {step.foreach} is not a list")
            for item in items[:packs_settings().foreach_max]:
                yield from _exec(pack, step.do, {**ctx, step.as_: item}, run_chop)


def _run_file(run_id: str) -> Path:
    return LOGS_DIR / "packs" / f"{run_id}.json"


class PackRun:
    """One flow run. Its journal (finished Chops with their outputs, answers given) is saved after every step, so after
    a restart the run is rebuilt by fast-forwarding through the journal: finished Chops are not run again."""

    def __init__(self, pack: Pack, inputs: dict[str, str], run_chop: RunChop, run_id: str | None = None,
                 journal: list[dict[str, Any]] | None = None) -> None:
        self.id = run_id or f"pack_{uuid.uuid4().hex[:10]}"
        self.pack, self.inputs, self._run_chop = pack, inputs, run_chop
        self.ctx: dict[str, Any] = {"inputs": inputs, "answers": {}, "results": [],
                                    "last": {"chop": None, "text": "", "texts": []}}
        self.gen = _exec(pack.name, pack.flow, self.ctx, self._chop)
        self.replaying = list(journal or [])
        self.journal: list[dict[str, Any]] = []
        self.pause: dict[str, Any] | None = None
        self.state, self.error, self.started = "running", None, False
        self.asked = 0

    def _chop(self, slug: str, params: dict[str, str] | None) -> dict[str, Any]:
        if self.replaying:
            e = self.replaying[0]
            if e.get("chop") != slug or e["params"] != (params or {}):
                raise _Stop("the pack's flow changed since this run paused; start it again")
            self.journal.append(self.replaying.pop(0))
            return {"ok": True, "data": {"steps": e["outputs"]}}
        res = self._run_chop(slug, params)
        if res.get("ok"):
            self.journal.append({"chop": slug, "params": params or {}, "outputs": _outputs(res)})
        return res

    def advance(self, reply: Any = None) -> None:
        try:
            pause = self.gen.send(reply) if self.started else next(self.gen)
            self.started = True
            while pause["kind"] == "ask" and self.replaying:
                e = self.replaying.pop(0)
                if e.get("ask") != pause["id"]:
                    raise _Stop("the pack's flow changed since this run paused; start it again")
                self.journal.append(e)
                pause = self.gen.send(e["answer"])
            self.pause = pause
            self.state = "waiting" if pause["kind"] == "ask" else "failed"
            self.asked += pause["kind"] == "ask"
        except StopIteration:
            self.pause, self.state = None, "done"
        except _Stop as exc:
            self.pause, self.state, self.error = None, "stopped", str(exc)
        self.save()

    def answer(self, answer: dict[str, Any]) -> None:
        self.journal.append({"ask": self.pause["id"], "answer": answer})
        self.advance(answer)

    def save(self) -> None:
        f = _run_file(self.id)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"pack": self.pack.name, "inputs": self.inputs, "state": self.state, "pause": self.pause,
                                 "error": self.error, "asked": self.asked, "journal": self.journal}), encoding="utf-8")

    def view(self) -> dict[str, Any]:
        return {"run_id": self.id, "pack": self.pack.name, "state": self.state, "pause": self.pause,
                "error": self.error, "questions_asked": self.asked, "results": self.ctx["results"]}


RUNS: dict[str, PackRun] = {}
_RUNS_LOCK = threading.Lock()


def start(pack: Pack, inputs: dict[str, str], run_chop: RunChop) -> PackRun:
    unknown = sorted(set(inputs) - set(pack.inputs))
    missing = sorted(k for k, i in pack.inputs.items() if i.required and i.default is None and k not in inputs)
    if unknown or missing:
        raise ValueError(f"inputs: unknown {unknown}, missing {missing}")
    if not pack.flow:
        raise ValueError(f"pack {pack.name!r} has no flow yet: follow its playbook with its sources and tools")
    full = {k: i.default for k, i in pack.inputs.items() if i.default is not None} | inputs
    run = PackRun(pack, full, run_chop)
    with _RUNS_LOCK:
        RUNS[run.id] = run
    run.advance()
    return run


def _restore(run_id: str, action: str, run_chop: RunChop) -> PackRun:
    """A run this server does not hold (a restart): rebuild it from its journal to the same pause."""
    if not re.fullmatch(r"pack_[0-9a-f]{10}", run_id) or not _run_file(run_id).exists():
        raise KeyError(f"no pack run {run_id!r}")
    saved = json.loads(_run_file(run_id).read_text(encoding="utf-8"))
    if saved["state"] not in ("waiting", "failed"):
        raise ValueError(f"run is {saved['state']}")
    run = PackRun(get(saved["pack"]), saved["inputs"], run_chop, run_id, saved["journal"])
    if saved["state"] == "failed" and action == "stop":
        run.journal, run.state, run.error = saved["journal"], "stopped", "stopped by the agent"
        run.save()
    else:
        run.advance()  # fast-forward; a failed run's Chop runs again here, which is the retry
        run.asked = saved["asked"]
    with _RUNS_LOCK:
        RUNS[run_id] = run
    return run


def proceed(run_id: str, action: str, answer: Any, run_chop: RunChop | None = None) -> PackRun:
    run = RUNS.get(run_id)
    if run is None:
        if run_chop is None:
            raise KeyError(f"no pack run {run_id!r} in this server")
        run = _restore(run_id, action, run_chop)
        if action == "retry" or (action == "stop" and run.state != "waiting"):
            return run
    if run.state == "waiting" and action == "answer":
        if problem := check_answer(answer, run.pause["want"]):
            raise ValueError(problem)
        run.answer(answer)
    elif run.state == "failed" and action in ("retry", "stop"):
        run.advance(action)
    elif action == "stop" and run.state == "waiting":
        run.gen.close()
        run.pause, run.state, run.error = None, "stopped", "stopped by the agent"
        run.save()
    else:
        raise ValueError(f"run is {run.state}; expected answer (waiting) or retry/stop (failed)")
    return run


def _selfcheck() -> None:
    ctx = {"inputs": {"q": "x"}, "answers": {"a": {"links": [1, 2]}}, "item": {"u": "y"}}
    assert resolve("{answers.a.links}", ctx) == [1, 2] and resolve("go {inputs.q}/{item.u}", ctx) == "go x/y"
    assert check_answer({"line": "hi"}, {"line": "str"}) is None and check_answer({"line": 1}, {"line": "str"})
    assert When(value="x", contains="Bo").holds("Bob") and When(value="x", empty=True).holds("")
    assert When(value="x", equals=None).holds(None) and not When(value="x", not_equals="a").holds("a")
    for p in load_all().values():
        assert p.sources, p.name


if __name__ == "__main__":
    _selfcheck()
    print("ok")
