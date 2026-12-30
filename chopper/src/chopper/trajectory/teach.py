"""Teach mode (B15): the user does a task by hand in a Chopper browser window and it becomes a Chop.

A page script (teach.js) reports each click, typed value and Enter with the element's role, name and position;
Chopper names the element from its own aria snapshot, as find_elements would, so a replay re-finds it the same way.
The steps are the recorder's (browser_navigate / browser_click / browser_type / browser_check / browser_select_option /
browser_copy_text, save_text); a copied text typed into a later field becomes {{copied:name}};
typed values and dropdown choices the user ticks become $param inputs. Password fields are never recorded.
"""
from __future__ import annotations

import copy
import re
import threading
import time
from pathlib import Path
from typing import Any

from ..core.changes import Signal
from ..core.discovery import Node, engine
from ..core.redaction.boundary import redact_value
from ..core.settings import browser_settings, replay_settings
from ..db.store import ChopStore
from ..surfaces.browser import surface
from .record import make_step, norm

_JS = f"window.__chopperWhere = {surface._WHERE_JS.strip()};\n" + Path(__file__).with_name("teach.js").read_text(encoding="utf-8")
_PARAM = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


CHANGED = Signal()  # a step or note was recorded, or teaching ended by itself


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active = False
        self.steps: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self.cache: dict[str, Node] | None = None
        self.last_act = 0.0
        self.clip = ("", "")  # last copied: name, text (never leaves this process)
        self.run = 0  # which start() this is: an old pump must not end a newer one
        self.browser = ""  # extension (a tab in the user's Chrome) | chopper


_S = _State()
_SAVING = threading.Lock()  # Save pressed twice saves once


def _window() -> str:
    return browser_settings().teach_window


def _match(graph: dict[str, Node], ev: dict[str, Any]) -> Node | None:
    """The snapshot element under the reported point with the reported role + name, else the best fallback."""
    x, y = ev.get("x", -1), ev.get("y", -1)
    real = [n for n in graph.values() if n.actions and "." not in n.ref and n.ref != "0"]
    inside = [n for n in real if n.rect and n.rect[0] <= x <= n.rect[2] and n.rect[1] <= y <= n.rect[3]]
    same = [n for n in real if n.role == ev.get("role") and (norm(n.name) == norm(ev.get("name"))
                                                             or not ev.get("name") and n in inside)]
    want = "type" if ev["k"] == "type" else "click"
    for pool in ([n for n in inside if n in same], same if len(same) == 1 else [], [n for n in inside if want in n.actions]):
        if pool:
            return min(pool, key=lambda n: (n.rect[2] - n.rect[0]) * (n.rect[3] - n.rect[1]) if n.rect else 1 << 30)
    return None


def _on_event(w, ev: dict[str, Any]) -> None:
    """Binding callback: Playwright calls made here deadlock, so queue the work behind it on the window's thread."""
    with _S.lock:
        _S.last_act = time.monotonic()
    w.exec.submit(_record, w, ev, _S.cache).add_done_callback(lambda _: CHANGED.bump())


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())  # rich editors rewrite spaces and line breaks


def _copied(ev: dict[str, Any]) -> None:
    with _S.lock:
        if not _S.active:
            return
        if ev["k"] == "copylost":
            _S.notes.append("A Copy button was used, but Chopper could not tell which text it copied. Select the text and "
                            "press Ctrl+C, or use \"Copy a text\".")
            return
        if ev.get("button") and _S.steps and _S.steps[-1]["tool"] == "browser_click":
            _S.steps.pop()  # the copy step replaces the click: a replay leaves the user's clipboard alone
        same = _S.steps and _S.steps[-1]["tool"] == "browser_copy_text" and _S.steps[-1]["inputs"]["where"] == ev["where"]
        if same:
            _S.steps.pop()
        n = sum(s["tool"] == "browser_copy_text" for s in _S.steps) + 1
        name = "answer" if n == 1 else f"answer_{n}"
        text = " ".join(ev["text"].split())
        _S.steps.append({"tool": "browser_copy_text", "inputs": {"name": name, "where": ev["where"], "window": _window()},
                         "label": f'"{text[:60]}{"…" if len(text) > 60 else ""}"', "unsure": ev["where"]["nth"] < 0})
        _S.clip = (name, ev["text"])


def pick() -> dict[str, Any]:
    """The user's next click in the taught page chooses a text to copy instead of clicking."""
    if not (_S.active and _S.steps):  # the first step is recorded once the page is open and watched
        return {"ok": False, "error": {"message": "start teaching first, and wait until the page is open"}}
    return surface._run(_window(), lambda w: (w.page.evaluate("window.__chopperPick()"), _raise_page(w), {"ok": True})[2])


def _raise_page(w) -> None:
    surface._raise(w, "normal")


def save_text(name: str, append: bool) -> dict[str, Any]:
    """Add the step that saves the last copied text to a file."""
    _drain()
    with _S.lock:
        if not _S.active or not _S.clip[0]:
            return {"ok": False, "error": {"message": "copy a text first"}}
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", name):
            return {"ok": False, "error": {"message": "file name: letters, digits, '-' and '_', like 'answers'"}}
        _S.steps.append({"tool": "save_text", "inputs": {"name": name, "text": f"{{{{copied:{_S.clip[0]}}}}}", "append": append},
                         "label": f"{name}.txt", "unsure": False})
    return {"ok": True}


def _record(w, ev: dict[str, Any], before: dict[str, Node] | None) -> None:
    if ev["k"] in ("copy", "copylost"):
        return _copied(ev)
    graphs = []
    try:  # the page now; if the click navigated, the snapshot from before the event names the element
        graphs.append(engine.build(surface._source(w, w.page))[0])
    except Exception:
        pass
    if before:
        graphs.append(before)
    node, path, nth = None, "", None
    for g in graphs:
        if node := _match(g, ev):
            path, nth = engine.path_of(g, node.ref), engine.nth_of(g, node.ref)
            break
    with _S.lock:
        if not _S.active:
            return
        if ev["k"] == "type" and ev.get("password"):
            _S.notes.append("A password field was not recorded: log in to the site before replaying.")
            return
        name = node.name if node else ev.get("name", "")
        role = node.role if node else ev.get("role", "generic")
        label = f'{role} "{name}"' if name else role
        el = {"$element": {"target": {"surface": "browser", "window": _window()}, "keyword": name or role,
                           "path": path or label, **({"nth": nth} if nth else {})}}
        last = _S.steps[-1] if _S.steps else None
        if ev["k"] == "click":
            _S.steps.append({"tool": "browser_click", "inputs": {"ref": el, "window": _window()},
                             "label": label, "unsure": node is None})
            return
        if ev["k"] in ("check", "select"):
            tool, inputs = (("browser_check", {"checked": bool(ev.get("checked"))}) if ev["k"] == "check"
                            else ("browser_select_option", {"value": ev.get("value", "")}))
            step = {"tool": tool, "inputs": {"ref": el, **inputs, "window": _window()}, "label": label,
                    "unsure": node is None}
            if last and last["tool"] == tool and last["inputs"]["ref"] == el:
                _S.steps[-1] = step  # changed the same box or dropdown again: the last state wins
            else:
                _S.steps.append(step)
            return
        value = ev.get("value", "")
        if (not value.strip() and not ev.get("submit") and last and last["tool"] == "browser_type"
                and last["inputs"]["submit"] and last["inputs"]["ref"] == el):
            return  # a chat box empties itself after sending: not the user's typing
        if _S.clip[1].strip() and _same(value, _S.clip[1]):
            value = f"{{{{copied:{_S.clip[0]}}}}}"  # pasted what was copied: the new text goes there on a replay
        step = {"tool": "browser_type", "inputs": {"ref": el, "text": value,
                                                   "submit": bool(ev.get("submit")), "window": _window()},
                "label": label, "unsure": node is None}
        if last and last["tool"] == "browser_type" and last["inputs"]["ref"] == el and not last["inputs"]["submit"]:
            _S.steps[-1] = step  # the same field again (typed more, or Enter after the change)
        else:
            _S.steps.append(step)


def _on_nav(w, frame) -> None:
    if frame != w.page.main_frame or not frame.url.startswith(("http://", "https://")):
        return
    with _S.lock:
        if not _S.active or time.monotonic() - _S.last_act < browser_settings().teach_nav_gap_s:
            return  # shortcut: a load soon after a click/Enter is that action's; a typed URL right after one is missed
        last = _S.steps[-1] if _S.steps else None
        if not (last and last["tool"] == "browser_navigate" and last["inputs"]["url"] == frame.url):
            _S.steps.append({"tool": "browser_navigate", "inputs": {"url": frame.url, "window": _window()},
                             "label": frame.url, "unsure": False})
    CHANGED.bump()


def _pump(run: int) -> None:
    def tick(w):
        _S.cache = engine.build(surface._source(w, surface._require_page(w)))[0]
        return {"ok": True}
    while _S.active and _S.run == run:
        surface._run(_window(), tick)  # each call also delivers the page's teach events
        if not surface.is_open(_window()):  # the user closed it, or pressed Stop in the extension: they are done
            time.sleep(browser_settings().teach_snapshot_s)  # let its last events be recorded
            with _S.lock:
                if _S.active and _S.run == run:
                    _S.active = False
                    _S.notes.append("Teaching ended when the page was closed or stopped. The steps so far are kept.")
            CHANGED.bump()
            return
        time.sleep(browser_settings().teach_snapshot_s)


def start(url: str) -> dict[str, Any]:
    with _S.lock:
        if _S.active:
            return {"ok": False, "error": {"code": "POLICY", "message": "already teaching; stop first"}}
        _S.run += 1
        _S.active, _S.steps, _S.notes, _S.cache, _S.last_act, _S.clip = True, [], [], None, time.monotonic(), ("", "")
    surface.close(_window(), handover=False)  # a fresh page: a binding can be added to a page only once
    res = surface.navigate(url, _window())
    if not res.get("ok"):
        _S.active = False
        return res
    _S.browser = res["data"]["browser"]

    def setup(w):
        page = w.page
        page.expose_binding("__chopperTeach", lambda source, ev: _on_event(w, ev))
        page.add_init_script(_JS)
        page.evaluate(_JS)
        page.on("framenavigated", lambda frame: _on_nav(w, frame))
        with _S.lock:
            _S.steps.append({"tool": "browser_navigate", "inputs": {"url": page.url, "window": _window()},
                             "label": page.url, "unsure": False})
        return surface._raise(w, "normal")  # the user's window: forms they send pass the network backstop
    out = surface._run(_window(), setup)
    if not out.get("ok"):
        _S.active = False
        return out
    threading.Thread(target=_pump, args=(_S.run,), daemon=True, name="chopper-teach-pump").start()
    threading.Thread(target=redact_value, args=("ready",), daemon=True, name="chopper-teach-warm").start()  # saving needs the privacy model, slow to load
    return status()


def status() -> dict[str, Any]:
    with _S.lock:
        steps = [{"i": i, "tool": s["tool"], "label": s["label"], "unsure": s["unsure"],
                  "text": s["inputs"].get("text", s["inputs"].get("value")), "submit": s["inputs"].get("submit", False),
                  "append": s["inputs"].get("append", False),
                  "checked": s["inputs"].get("checked")}
                 for i, s in enumerate(_S.steps)]
        return {"ok": True, "active": _S.active, "window": _window(), "browser": _S.browser, "steps": steps, "notes": list(dict.fromkeys(_S.notes))}


def _drain() -> None:
    """Wait for events still queued on the window's thread, so the user's last action is not lost."""
    if _S.active and surface.is_open(_window()):
        surface._run(_window(), lambda w: {"ok": True})


def stop() -> dict[str, Any]:
    _drain()
    with _S.lock:
        _S.active = False
    surface.close(_window(), handover=False)
    return status()


def discard() -> dict[str, Any]:
    stop()
    with _S.lock:
        _S.steps, _S.notes, _S.clip = [], [], ("", "")
    return {"ok": True}


def _path(raw: str) -> str:
    """As find_elements returns it (redacted, then shortened); make_step drops the placeholder numbers."""
    return engine.shorten_labels(redact_value(raw))


def save(store: ChopStore, slug: str, title: str, params: dict[str, str], directions: str = "") -> dict[str, Any]:
    """params: step index (as shown by status) -> param name, for typed values that change per run."""
    slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")  # "Add order" is add-order
    params = {i: re.sub(r"[^a-z0-9]+", "_", n.lower()).strip("_") for i, n in params.items()}
    with _SAVING:
        return _save(store, slug, title, params, directions)


def _save(store: ChopStore, slug: str, title: str, params: dict[str, str], directions: str) -> dict[str, Any]:
    with _S.lock:
        if _S.active:
            raise ValueError("stop teaching first")
        if not _S.steps:
            raise ValueError("nothing taught yet")
        taught = copy.deepcopy(_S.steps)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,59}", slug or ""):
        raise ValueError("give the Chop a name of up to 60 letters or digits, like 'Order form'")
    if len(directions) > replay_settings().directions_max_chars:
        raise ValueError(f"directions: at most {replay_settings().directions_max_chars} characters")
    names = list(params.values())
    if len(set(names)) != len(names) or not all(_PARAM.match(n) for n in names):
        raise ValueError("name every ticked input, each differently, starting with a letter, like 'customer'")
    steps = []
    for i, s in enumerate(taught):
        inputs = s["inputs"]
        if "ref" in inputs:
            el = inputs["ref"]["$element"]
            el["path"] = _path(el["path"])
        if str(i) in params:
            field = {"browser_type": "text", "browser_select_option": "value"}.get(s["tool"])
            if not field:
                raise ValueError(f"step {i} is not a typed value or a dropdown choice")
            inputs[field] = {"$param": params[str(i)]}
        steps.append(make_step(f"s{len(steps) + 1:03d}", s["tool"], inputs))
    steps.append(make_step(f"s{len(steps) + 1:03d}", "browser_close", {"window": _window()}))
    chop_id = store.chop_id(slug) or store.create_chop(slug, title or slug)
    if directions.strip():
        store.set_directions(slug, directions)
    parent = store.latest_verified(slug)
    version_id = store.add_version(chop_id, steps, "human", parent.version_id if parent else None)
    store.set_version_status(version_id, "verified")  # the user just did every step by hand
    with _S.lock:
        _S.steps, _S.notes = [], []
    latest = store.latest_verified(slug)
    return {"ok": True, "slug": slug, "version": latest.version if latest else None, "steps": len(steps),
            "params": sorted(names)}
