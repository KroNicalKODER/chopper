"""Local live viewer: streams Chopper named desktops to a browser as MJPEG.

Localhost-only, and only for a browser the app itself opened (lock.py). Frames show
whatever is on those desktops (unredacted pixels). Frames
are kept in memory only, never written to disk or sent anywhere else.
"""
from __future__ import annotations

import base64
import json
import os
import queue
import re
import socketserver
import sys
import threading
import time
import zlib
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..core import eventlog
from ..core.paths import DATA_DIR, LOGS_DIR, RUN_SCREENS_DIR, WATCHED_FILE, ensure_dirs
import psutil

from ..agent import jobs as agent_jobs
from ..agent import NEWS, AgentAdapter, catalog, connect, make_adapter, remember_user_text
from ..db.store import SqliteChopStore
from ..core.changes import Signal, watch, when_ended
from ..core.osys import open_file
from ..core import first_run, pictures, usertasks, workers
from ..core.settings import agent_settings, browser_settings, profile_settings, replay_settings, tasks_settings
from ..surfaces.browser import bridge, documents, surface
from ..surfaces.browser.surface import FRAME_GLOB, frame_file
from ..surfaces.desktop import AVAILABLE as DESKTOP, sessions
from . import form_runs, lock, settings
from ..trajectory import offer, teach
from ..packs import engine
from ..db import vault_store
from .push import Hub
from .workers import POOL, adapter_pids

if DESKTOP:
    import win32api
    import win32event
    import win32service

    from ..surfaces.desktop import ipc
    from ..surfaces.desktop.protocol import ENV_EXPECTED_DESKTOP, close_event_name
    from ..surfaces.desktop.winapi import process

HANDED_DIR = sessions.HANDED_DIR
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_WINDOW_KEY_RE = re.compile(r"^\d+_[A-Za-z0-9_-]{1,40}$")  # <pid>_<window name>, see surfaces/browser


def _browser_windows() -> list[dict]:
    """Every Chopper process's open browser windows. A window with a fresh live frame is listed; one without (its page is
    still opening, or too busy to draw) stays listed for a while if its process lives and nobody closed it."""
    out, now = [], time.time()
    keys = {p.stem[len("browser_"):] for pattern in (FRAME_GLOB, "browser_*.json") for p in LOGS_DIR.glob(pattern)}
    for key in filter(_WINDOW_KEY_RE.match, keys):
        meta = surface._read_meta(key)
        if meta.get("closed_by_user"):
            continue
        frame, info = (_mtime(p) for p in (frame_file(key), surface.meta_file(key)))
        last = frame or info
        if last is None:
            continue
        age = now - last
        waited = min(age, now - _watch_since) if surface.watched() else 0  # nobody looks: it was not asked to draw
        if age >= settings.BROWSER_STALE_S and not (
                info and not meta.get("handed") and waited < settings.BROWSER_BUSY_S
                and usertasks.owner_alive(int(meta.get("pid") or 0), info)):
            continue
        name = key.split("_", 1)[1]
        busy = waited >= settings.BROWSER_STALE_S
        out.append({"key": key, "name": name, "busy": busy, "at": last if busy else None, "drawn": frame is not None, "kept": name.startswith("kept-"),
                    "extension": bool(meta.get("extension"))})
    return sorted(out, key=lambda w: w["key"])


_visible: dict[str, bool] = {}  # connected page -> it is in front of the user, not a tab in the background
_watch_since = 0.0


def _watching() -> None:
    """Chopper's browser windows draw pictures while a page is in front of someone, and for a moment after each call."""
    global _watch_since
    if not surface.watched():
        _watch_since = time.time()
    WATCHED_FILE.write_text(str(os.getpid()) if any(list(_visible.values())) else "")


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _decided() -> list[dict]:
    """How recently finished tasks ended, so the page can tell the user what their click did."""
    since = time.time() - settings.DECIDED_S
    out = []
    for t in usertasks.all_tasks():
        if t.state in usertasks.FINAL and t.updated >= since:
            error = (t.result or {}).get("error")
            out.append({"id": t.id, "kind": t.kind, "state": t.state, "reason": t.reason, "site": t.detail.get("site"),
                        "error": error.get("message") if isinstance(error, dict) else error})
    return out
_BOUNDARY = "chopperframe"


def _run_screens(run_id: str) -> dict | None:
    try:
        return json.loads((RUN_SCREENS_DIR / f"{run_id}.json").read_text())
    except (OSError, ValueError):
        return None


def list_desktops() -> list[str]:
    if not DESKTOP:
        return []
    names = win32service.GetProcessWindowStation().EnumDesktops()
    return sorted(n for n in names if n.startswith(settings.DESKTOP_PREFIX) and _NAME_RE.match(n))


class Feed:
    """One capture child per desktop, shared by every viewer of that desktop."""

    def __init__(self, desktop: str):
        self.desktop = desktop
        self.cond = threading.Condition()
        self.jpeg: bytes | None = None
        self.pictures = 0  # how many different ones came
        self.windows: list[str] = []
        self.had_windows = False  # once true, an empty desktop means its session ended (the capture child lingers)
        self.ts = 0.0
        self.error = ""
        self.clients = 0
        self.last_client = time.monotonic()
        self.alive = True
        env = {**os.environ, ENV_EXPECTED_DESKTOP: desktop, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"}
        self.proc = process.launch_with_pipes([sys.executable, "-m", "chopper.viewer.capture"], desktop,
                                              LOGS_DIR / f"viewer_capture_{desktop}.log", env=env)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        try:
            while self.alive:
                msg = ipc.read_message(self.proc.stdout)
                if msg is None:
                    break
                with self.cond:
                    if msg.get("type") == "frame":
                        if "jpeg" in msg:
                            self.jpeg = base64.b64decode(msg["jpeg"])
                            self.pictures += 1
                        news = not self.ts or self.windows != msg.get("windows", [])
                        self.windows, self.ts = msg.get("windows", []), msg.get("ts", 0.0)
                        self.had_windows = self.had_windows or bool(self.windows)
                    elif msg.get("type") == "error":
                        self.error, news = str(msg.get("detail", "")), True
                    self.cond.notify_all()
                if news:
                    HUB.poke("screens")
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            if self.alive:
                _ended_at[self.desktop] = time.monotonic()
            self.stop()
            _screens_gone()
            threading.Timer(settings.LET_GO_S + 0.2, _screens_gone).start()  # by then the desktop is gone, or gets a new capture

    def stop(self) -> None:
        if not self.alive:
            return
        self.alive = False
        try:
            if win32event.WaitForSingleObject(self.proc.process_handle, 0) != win32event.WAIT_OBJECT_0:
                win32api.TerminateProcess(self.proc.process_handle, 0)
            win32api.CloseHandle(self.proc.process_handle)
        except Exception:
            pass
        with self.cond:
            self.cond.notify_all()


_feeds: dict[str, Feed] = {}
_feeds_lock = threading.Lock()
_feeds_there = threading.Event()  # the reaper sleeps while there is none
_ended_at: dict[str, float] = {}  # desktop -> when its last capture ended by itself
_closed: set[str] = set()  # screens the user closed: a new capture would only keep the empty desktop alive


def _screens_gone() -> None:
    HUB.poke("screens", "tasks")  # tasks: a finished job's question ends with its last window


def get_feed(desktop: str) -> Feed:
    with _feeds_lock:
        feed = _feeds.get(desktop)
        if feed is None or not feed.alive:
            feed = _feeds[desktop] = Feed(desktop)
            _feeds_there.set()
        return feed


_windows_changed, _tasks_changed = Signal(), Signal()  # bumped by _file_changed


def _adopter() -> None:
    """Take over browser windows other Chopper processes are done with; they stay until the user closes them."""
    while True:
        seen = _windows_changed.n
        for key in surface.handed_keys(_windows_changed.bump):
            try:
                surface.adopt(key)
            except Exception:
                pass
        _windows_changed.wait(seen, tasks_settings().recheck_s)


def close_screen(body: dict) -> dict:
    """The user's x: a desktop's worker closes its apps and exits; a browser window closes."""
    if body.get("browser"):
        key = str(body["browser"])
        out = surface.close_by_user(key)
        # the page may still show the key it had before the app took it over
        return out if out["ok"] else surface.close_by_user(surface.kept_key(key))
    desktop = str(body.get("desktop", ""))
    if not (_NAME_RE.match(desktop) and desktop in list_desktops()):
        return {"ok": False, "error": "unknown screen"}
    try:
        event = win32event.OpenEvent(win32event.EVENT_MODIFY_STATE, False, close_event_name(desktop))
        win32event.SetEvent(event)
        win32api.CloseHandle(event)
    except Exception as exc:  # a worker from before this change: no close event
        return {"ok": False, "error": f"this screen cannot be closed from here ({exc})"}
    (HANDED_DIR / f"{desktop}.json").unlink(missing_ok=True)
    _closed.add(desktop)
    with _feeds_lock:  # the capture child is a thread on that desktop too: let it close now, not after its idle timeout
        feed = _feeds.pop(desktop, None)
    if feed:
        feed.stop()
    return {"ok": True}


def _reaper() -> None:
    while True:
        _feeds_there.wait()
        time.sleep(2)
        with _feeds_lock:
            for name, feed in list(_feeds.items()):
                idle = feed.clients == 0 and time.monotonic() - feed.last_client > settings.IDLE_STOP_S
                if idle or not feed.alive:
                    feed.stop()
                    _feeds.pop(name, None)
            if not _feeds:
                _feeds_there.clear()


_store_lock = threading.Lock()


@cache
def _open_store() -> SqliteChopStore:
    return SqliteChopStore()


def _store() -> SqliteChopStore:
    with _store_lock:  # opening runs Alembic, which is not thread-safe; request threads race on the first poll
        return _open_store()


_CHAT_RE = re.compile(r"^c\d{1,2}$")
CHATS_DIR = LOGS_DIR / "chats"  # one transcript per open chat tab (local, gitignored), removed when the tab is closed
_chats: dict[str, AgentAdapter] = {}  # chat tab id -> its own agent process; "c1" exists on first use
_chats_lock = threading.Lock()
_restored: set[str] = set()  # chats brought back from the last session and not written to since


def _get_agent(chat: str = "c1", create: bool = True) -> AgentAdapter | None:
    with _chats_lock:
        if chat not in _chats and create and _CHAT_RE.match(chat) and len(_chats) < agent_settings().max_chats:
            # the known-terms file is shared by every chat: start it fresh only when no other chat is open
            _chats[chat] = _make_chat(chat, fresh=not _chats)
        return _chats.get(chat)


def _is_fast(chat: str) -> bool:
    f = CHATS_DIR / f"{chat}.mode"
    return f.exists() and f.read_text(encoding="utf-8").strip() == "fast"


def _make_chat(chat: str, fresh: bool, ai: str | None = None, mode: str | None = None) -> AgentAdapter:
    """ai, mode: the user's choice, kept next to the transcript; None = what was chosen before."""
    if mode is not None:
        (CHATS_DIR / f"{chat}.mode").write_text(mode, encoding="utf-8")
    chosen = CHATS_DIR / f"{chat}.ai"
    if ai is None:
        ai = chosen.read_text(encoding="utf-8").strip() if chosen.exists() else ""
    else:
        chosen.write_text(ai, encoding="utf-8")
    return make_adapter(fresh_chat=fresh, store=CHATS_DIR / f"{chat}.jsonl", label=f"Chat {chat[1:]}", ai=ai,
                        fast=_is_fast(chat))


def _choose_ai(chat: str, ai: str | None, mode: str | None) -> str:
    """Another AI or mode for a chat nothing was said in yet; "" or why not."""
    if mode not in (None, "fast", "careful"):
        return "no such mode"
    if ai is not None and ai not in {a["id"] for a in catalog.available()}:
        return "no such AI"
    with _chats_lock:
        agent = _chats.get(chat)
        if agent is None:
            return "no such chat"
        if agent.busy or any(e.kind == "user" for e in agent.events(0)):
            return "this chat has begun; open a new chat to change this"
        _chats[chat] = _make_chat(chat, fresh=False, ai=ai, mode=mode)
    agent.stop()
    return ""


def _new_chat(ai: str | None = None, mode: str | None = None) -> str | None:
    with _chats_lock:
        if len(_chats) >= agent_settings().max_chats:
            return None
        chat = next(f"c{i}" for i in range(1, agent_settings().max_chats + 2) if f"c{i}" not in _chats)
        _chats[chat] = _make_chat(chat, fresh=not _chats, ai=ai, mode=mode)
        return chat


def _close_chat(chat: str) -> None:
    with _chats_lock:
        agent = _chats.pop(chat, None)
        _restored.discard(chat)
    if agent is not None:
        agent.stop()
    for f in (CHATS_DIR / f"{chat}{end}" for end in (".jsonl", ".session", ".ai", ".mode")):
        f.unlink(missing_ok=True)


def _restore_chats() -> None:
    """Chat tabs open when the Chopper app last stopped come back with their transcripts; the agent resumes on send."""
    CHATS_DIR.mkdir(parents=True, exist_ok=True)
    found = sorted((p for p in CHATS_DIR.glob("c*.jsonl") if _CHAT_RE.match(p.stem)), key=lambda p: int(p.stem[1:]))
    with _chats_lock:
        for p in found[:agent_settings().max_chats]:
            _chats[p.stem] = _make_chat(p.stem, fresh=False)
            if p.stat().st_size:
                _restored.add(p.stem)


@cache
def _markdown():
    from markdown_it import MarkdownIt
    # html off: raw HTML in the agent's text is escaped; markdown-it refuses javascript:/vbscript:/file: links
    return MarkdownIt("commonmark", {"html": False}).enable("table")


def _with_html(event: dict) -> dict:
    """The agent's replies are Markdown: send them rendered (tables, lists, code) next to the plain text."""
    if event.get("kind") == "text" and event.get("text"):
        event["html"] = _markdown().render(event["text"])
    return event


def _files() -> list[Path]:
    """Text files saved by save_text, newest first."""
    return sorted(documents.files_dir().glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)


def _teach(body: dict) -> dict:
    """Teach mode (B15): start on a URL, stop, discard, or save the taught steps as a Chop."""
    action = body.get("action")
    if action == "start":
        return teach.start(str(body.get("url", "")).strip())
    if action in ("stop", "discard", "pick"):
        return getattr(teach, action)()
    if action == "save_text":
        return teach.save_text(str(body.get("name", "")).strip(), body.get("append") is True)
    if action == "save":
        params = body.get("params") or {}
        if not isinstance(params, dict):
            return {"ok": False, "error": {"message": "params must map step numbers to names"}}
        try:
            return teach.save(_store(), str(body.get("slug", "")).strip(), str(body.get("title", "")).strip(),
                              {str(k): str(v).strip() for k, v in params.items()}, str(body.get("directions", "")))
        except ValueError as exc:
            return {"ok": False, "error": {"message": str(exc)}}
    return {"ok": False, "error": {"message": "action must be start, pick, save_text, stop, discard or save"}}




def _chat_list() -> list[dict]:
    with _chats_lock:
        items = list(_chats.items())
    out = []
    for chat, agent in sorted(items, key=lambda kv: int(kv[0][1:])):
        first = next((e.text for e in agent.events(0) if e.kind == "user" and not e.text.startswith(agent_jobs.TASK_NOTE)), "")
        out.append({"id": chat, "busy": agent.busy, "title": first[:40] or "New chat"})
    return out


def _chat_of(pid: int) -> AgentAdapter | None:
    """The chat whose agent runs that MCP server."""
    from ..agent import StubAdapter
    with _chats_lock:
        chats = list(_chats.values())
    if len(chats) == 1 and isinstance(chats[0], StubAdapter):
        return chats[0]
    return next((ad for ad in chats if pid in (adapter_pids(ad) or ())), None)


_held_back = threading.Event()  # a finished task waits for its agent to end its turn


def _agent_news() -> None:
    HUB.poke("chats", "chat", "agents", "jobs")
    POOL.changed.bump()
    if _held_back.is_set():
        _tasks_changed.bump()


def _process_ended() -> None:
    HUB.poke("tasks", "browser", "agents")


def _task_notifier() -> None:
    """Tell each idle hosted agent (the chat agent and every worker) which of its own tasks the user finished."""
    from ..agent import StubAdapter
    while True:
        seen, again, failed = _tasks_changed.n, False, False
        _held_back.set()  # before looking: a turn that ends meanwhile counts
        try:
            with _chats_lock:
                chats = list(_chats.values())
            agents = [(ad, None if isinstance(ad, StubAdapter) and len(chats) == 1 else set()) for ad in chats] + \
                     [(ad, set()) for ad in POOL.adapters().values()]
            for agent, unknown in agents:
                pids = adapter_pids(agent, unknown)
                done = [t for t in usertasks.all_tasks() if t.state in usertasks.FINAL and not t.seen
                        and t.kind not in usertasks.APP_KINDS and t.state != "expired" and (pids is None or t.pid in pids)]
                if done and agent.busy:
                    again = True
                    continue
                if not done:
                    continue
                lines = [f"- {t.kind} in window '{t.window}' ({t.reason}): {t.state}"
                         + ("" if t.state != "approved" else " (call browser_screenshot again)" if t.kind == "picture"
                            else " (Chopper already did the approved action)")
                         + (f": {t.result['answer']}" if t.kind == "question" and t.result else "") for t in done]
                for t in done:
                    usertasks.update(t.id, seen=True)
                agent.send(agent_jobs.TASK_NOTE + "\n" + "\n".join(lines) + "\nContinue.")
        except Exception:
            again = failed = True  # best effort; the agent can also call wait_for_user_tasks
        if not again:
            _held_back.clear()
        _tasks_changed.wait(seen, settings.TASK_NOTIFY_S if failed else tasks_settings().recheck_s)


# -- what the page is told, and when (push.py) ------------------------------------

def _finished_screens(task: usertasks.UserTask) -> list[str]:
    """Which windows of a finished job are still open."""
    desktops, keys = set(list_desktops()), {w["key"] for w in _browser_windows()}
    return [s for s in task.detail.get("screens", []) if s.removeprefix("desktop:") in desktops or
            any(k == s.removeprefix("browser:") or k == surface.kept_key(s.removeprefix("browser:")) for k in keys)]


def _finish_job(task: usertasks.UserTask, yes: bool, title: str) -> None:
    """The user's answer at the end of a job: the app acts itself, the agent that did the job may be gone."""
    if task.kind == "save_chop":
        return offer.answer(_store(), task, yes, title)
    for s in task.detail.get("screens", []) if yes else []:
        kind, _, key = s.partition(":")
        close_screen({"desktop": key}) if kind == "desktop" else surface.close_finished(key)
    usertasks.update(task.id, state="approved" if yes else "rejected", seen=True)


def _tasks_state() -> dict:
    for t in usertasks.open_tasks():  # its windows are gone: nothing left to ask (a window changes hands for a few seconds)
        if t.kind == "close_windows" and time.time() - t.created > settings.HANDOVER_S and not _finished_screens(t):
            usertasks.update(t.id, state="expired", seen=True)
        elif t.kind not in usertasks.APP_KINDS:
            when_ended(t.pid, _process_ended)
    notices = [t.model_copy(update={"batch": None}) for t in usertasks.lapsed_notices()]
    return {"tasks": [t.model_dump() for t in usertasks.open_tasks() + notices], "decided": _decided(),
            "untold": [{"id": t.id, "state": t.state, "reason": t.reason} for t in usertasks.untold(settings.UNTOLD_S)]}


def _runs_state() -> dict:
    return {"runs": [{**r, "screens": _run_screens(r["run_id"])} for r in _store().recent_runs(settings.RUNS_LIMIT)]}


def _chops_state() -> dict:
    store = _store()
    return {"chops": [{**c, "run": form_runs.info(store, c)} for c in store.list_chops()], "files": [p.name for p in _files()[:settings.FILES_SHOWN]]}


def _browser_state() -> dict:
    if not _visible:  # asked by a program, not by the page's connection
        _watching()
    mode = browser_settings().mode if browser_settings().persistent else "chromium"
    ext = bridge.status() if browser_settings().persistent else None
    if surface.plain_chrome_open():
        when_ended(surface._plain_main().pid, _process_ended)
    return {"windows": _browser_windows(), "mode": mode, "picture_sites": pictures.always(),
            "extension": {"connected": ext is not None, "version": (ext or {}).get("version"),
                          "accepted": bridge.ACCEPTED.exists(), "folder": str(bridge.EXTENSION_DIR)},
            "signin_open": surface.plain_chrome_open()}


def _agents_state() -> dict:
    live = POOL.adapters()
    out = []
    for w in workers.all_workers()[-settings.AGENTS_LIMIT:]:
        ad = live.get(w.id)
        recent = [e.model_dump() for e in ad.events(0)[-settings.AGENT_EVENTS:]] if ad else []
        out.append({**w.model_dump(), "events": recent})
    return {"workers": out, "max_running": agent_settings().max_workers}


_WORKER_STATES = {"queued": "created", "waiting_user": "waiting", "done": "completed", "stopped": "cancelled"}


def _jobs_state() -> dict:
    """What agents worked on, newest first, and the AI calls and cost of all of it; Chops replay without either."""
    with _chats_lock:
        chats = dict(_chats)
    live, out = POOL.adapters(), []
    for chat, ad in chats.items():
        out += [{**j.model_dump(), "chat": chat} for j in agent_jobs.fold(ad.events(0), ad.busy, ad.asking)]
    for w in workers.all_workers()[-settings.AGENTS_LIMIT:]:
        done = agent_jobs.fold(ad.events(0), ad.busy, ad.asking) if (ad := live.get(w.id)) else []
        out.append({"title": w.title, "state": _WORKER_STATES.get(w.state, w.state), "started": w.created, "ended": done[-1].ended if done else 0,
                    "calls": sum(j.calls for j in done) if done else None, "tools": sum(j.tools for j in done),
                    "usd": (w.usage or {}).get("spent") or None, "worker": w.id})
    out = sorted(out, key=lambda j: j["started"])[::-1]
    return {"jobs": out[:settings.JOBS_LIMIT], "calls": sum(j["calls"] or 0 for j in out), "usd": round(sum(j["usd"] or 0 for j in out), 4)}


def _chats_state() -> dict:
    return {"chats": _chat_list(), "max": agent_settings().max_chats}


def _desktop_state(desktop: str) -> dict:
    feed = _feeds.get(desktop)
    if feed is None or not feed.alive:
        # a capture that found nothing to show has let go of the desktop: give Windows a moment to remove it
        if desktop in _closed or time.monotonic() - _ended_at.get(desktop, -1e9) < settings.LET_GO_S:
            return {"desktop": desktop, "windows": [], "error": "", "live": False, "ended": True, "finished": True}
        feed = get_feed(desktop)
    return {"desktop": desktop, "windows": feed.windows, "error": feed.error,
            "live": feed.alive and time.time() - feed.ts < settings.DESKTOP_FRESH_S,
            "ended": feed.had_windows and not feed.windows, "finished": (HANDED_DIR / f"{desktop}.json").exists()}


def _screens_state() -> dict:
    return {"desktops": [_desktop_state(d) for d in list_desktops()], "key": lock.STREAM_KEY}


def _chat_state(chat: str, agent: AgentAdapter, since: int) -> dict:
    return {"chat": chat, "from": since, "agent": agent.id, "mode": "fast" if _is_fast(chat) else "careful",
            "busy": agent.busy, "usage": agent.usage.view(),
            "restored": chat in _restored, "events": [_with_html(e.model_dump()) for e in agent.events(since)]}


_told: dict[str, tuple[int, int, str]] = {}  # chat -> (its agent, events sent, the rest of its state)


def _chat_news() -> list[dict]:
    """New lines of every chat, and a change of its state; the page drops lines it already has."""
    with _chats_lock:
        chats = dict(_chats)
    out = []
    for gone in set(_told) - set(chats):
        del _told[gone]
    for chat, agent in chats.items():
        who, n, rest = _told.get(chat, (0, 0, ""))
        news = _chat_state(chat, agent, n if who == id(agent) else 0)
        now = json.dumps({k: v for k, v in news.items() if k not in ("events", "from")})
        if news["events"] or now != rest or who != id(agent):
            out.append(news)
        _told[chat] = (id(agent), news["from"] + len(news["events"]), now)
    return out


_stale: set[str] = set()  # windows whose page got too busy to draw


def _gone_quiet() -> list[str]:
    """A window that no longer draws, or draws again, changes how it is shown."""
    now = time.time()
    stale = {k for k, (at, _) in _drawn.items() if now - at >= settings.BROWSER_STALE_S}
    if len(stale) < len(_drawn):
        HUB.look_in(settings.BROWSER_STALE_S)
    changed = stale != _stale
    _stale.clear()
    _stale.update(stale)
    return ["browser"] if changed else []


_drawn: dict[str, tuple[float, int]] = {}  # browser window -> (when its last frame came, what it showed)


def _frame_news() -> list[dict]:
    """Windows whose picture is another one than before; the page then loads it."""
    out = []
    for w in _browser_windows():
        key = w["key"]
        try:
            at, seen = _mtime(frame_file(key)), _drawn.get(key)
            if at is None or (seen and seen[0] == at):
                continue
            crc = zlib.crc32(frame_file(key).read_bytes())
        except OSError:
            continue  # being replaced: its next change is seen
        _drawn[key] = (at, crc)
        if not seen or seen[1] != crc:
            out.append({"key": key, "v": crc})
        if key in _stale:
            _gone_quiet()
            HUB.poke("browser")
        HUB.look_in(settings.BROWSER_STALE_S)
    return out


_TOPIC = (("tasks/", ("tasks",)), ("agents/", ("agents", "jobs")), ("run_screens/", ("runs",)), ("screens/", ("screens",)),
          ("chats/", ("chats", "chat", "jobs")), ("terminal_feed", ("terminal",)),
          ("changed_db", ("runs", "chops")), ("changed_desktops", ("screens",)))


def _file_changed(name: str | None) -> None:
    if name is None or name.startswith("tasks/"):
        _tasks_changed.bump()
    if name is None or name.startswith(("tasks/", "agents/")):
        POOL.changed.bump()
    if name is None or (name.startswith("browser_") and name.endswith(".json")):
        _windows_changed.bump()
    if name is None:
        return HUB.poke(*HUB.state, *HUB.news)
    if name.startswith("browser_"):
        if name.endswith(".jpg"):
            return HUB.poke("frame") if name[len("browser_"):-len(".jpg")] in _drawn else HUB.poke("frame", "browser")
        return HUB.poke("browser", "tasks") if name.endswith(".json") else None
    HUB.poke(*(t for prefix, topics in _TOPIC if name.startswith(prefix) for t in topics))


def _data_changed(name: str | None) -> None:
    if name is None or name.startswith(("extension/", "page_pictures")):
        HUB.poke("browser")
    if name is None or name.startswith("files/"):
        HUB.poke("chops")


HUB = Hub({"tasks": _tasks_state, "browser": _browser_state, "screens": _screens_state, "chats": _chats_state,
           "runs": _runs_state, "jobs": _jobs_state, "agents": _agents_state, "teach": teach.status, "chops": _chops_state,
           "terminal": lambda: {"events": eventlog.tail(120)}}, {"chat": _chat_news, "frame": _frame_news}, _gone_quiet)
NEWS.call, teach.CHANGED.call = _agent_news, lambda: HUB.poke("teach")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):  # keep the console quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the page was closed or reloaded before its answer came

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data).encode("utf-8"), "application/json")

    def _desktop_param(self, query: dict) -> str | None:
        name = (query.get("desktop") or [""])[0]
        return name if _NAME_RE.match(name) and name in list_desktops() else None

    def _local(self) -> bool:
        """Only this machine's own origin: a Host check stops DNS rebinding for every endpoint."""
        if self.headers.get("Host", "") in (f"127.0.0.1:{settings.PORT}", f"localhost:{settings.PORT}"):
            return True
        self._json({"error": "forbidden host"}, 403)
        return False

    def _known(self) -> bool:
        """A browser the app opened itself; other programs on this computer get nothing (lock.py)."""
        if lock.known(self.headers.get("Cookie")):
            return True
        self._json({"error": "locked: open Chopper itself, not this address"}, 403)
        return False

    def do_POST(self) -> None:
        try:
            self._post()
        finally:  # show the user's own change at once
            HUB.poke("tasks", "browser", "chats", "chat", "teach", "chops", "agents", "jobs", "screens")

    def _post(self) -> None:
        # The chat drives the desktop: refuse cross-site posts (a page cannot add X-Chopper without a CORS preflight,
        # and no preflight is ever answered) and anything that is not JSON.
        if not self._local():
            return
        if self.headers.get("X-Chopper") != "1" or not self.headers.get("Content-Type", "").startswith(
                "application/json"):
            return self._json({"error": "missing X-Chopper header or JSON body"}, 403)
        path = urlparse(self.path).path
        if path not in ("/api/open", "/api/confirm", "/api/quit") and not self._known():  # these give or approve nothing
            return
        limit = int(profile_settings().upload_max_mb * 1.4 * 2**20) if path == "/api/tasks/file" else 64_000  # base64
        length = int(self.headers.get("Content-Length", 0))
        if length > limit:
            return self._json({"error": f"too large (max {profile_settings().upload_max_mb:g} MB)"}, 413)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json({"error": "invalid JSON"}, 400)
        if path == "/api/chat":
            return self._to_agent(str(body.get("message", "")).strip(), str(body.get("chat") or "c1"))
        if path == "/api/chat/new":
            ai = str(body.get("ai") or "")
            mode = body.get("mode")
            chat = _new_chat(ai if ai in {a["id"] for a in catalog.available()} else None,
                             mode if mode in ("fast", "careful") else None)
            if chat is None:
                return self._json({"error": f"at most {agent_settings().max_chats} chats; close one first"}, 409)
            return self._json({"ok": True, "chat": chat})
        if path == "/api/chat/ai":
            problem = _choose_ai(str(body.get("chat", "")), body.get("ai"), body.get("mode"))
            return self._json({"error": problem}, 409) if problem else self._json({"ok": True})
        if path == "/api/chat/sign-in":
            agent = _get_agent(str(body.get("chat", "")), create=False)
            if agent is None or agent.busy or not hasattr(agent, "sign_in"):
                return self._json({"error": "nothing to sign in to here"}, 409)
            try:
                agent.sign_in()
            except OSError as exc:
                return self._json({"error": str(exc)}, 500)
            return self._json({"ok": True})
        if path == "/api/chat/close":
            _close_chat(str(body.get("chat", "")))
            return self._json({"ok": True})
        if path == "/api/tasks/file":
            return self._take_file(body)
        if path in ("/api/vault/set", "/api/vault/delete"):  # the user's own entries; values never come back out
            key = str(body.get("key", "")).strip()
            try:
                if path == "/api/vault/set":
                    vault_store.set_item(key, str(body.get("label", "")), str(body.get("category", "personal")),
                                         str(body.get("value", "")))
                elif not vault_store.delete_item(key):
                    return self._json({"error": "no such key"}, 404)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            _store().audit("vault_set" if path.endswith("set") else "vault_delete", {"key": key})
            return self._json({"ok": True})
        if path == "/api/tasks/decide":
            decision = str(body.get("decision", ""))
            ids = body.get("ids") or ([body["id"]] if body.get("id") else [])
            answer = str(body.get("answer", "")).strip() if decision == "answer" else None
            if decision == "dismiss" and isinstance(ids, list):  # the user read a "lapsed" notice
                lapsed = {t.id for t in usertasks.lapsed_notices()}
                for task_id in (i for i in ids if i in lapsed):
                    usertasks.update(task_id, dismissed=True)
                return self._json({"ok": True})
            if decision not in ("show", "done", "approve", "reject", "answer", "always") or not isinstance(ids, list) or not ids:
                return self._json({"error": "need id (or ids) and decision show/done/approve/reject/answer"}, 400)
            if decision == "answer" and not (0 < len(answer) <= settings.CHAT_MAX_CHARS):
                return self._json({"error": f"answer must be 1..{settings.CHAT_MAX_CHARS} chars"}, 400)
            open_ids = {t.id for t in usertasks.open_tasks()}
            bad = [i for i in ids if i not in open_ids]
            if bad:
                return self._json({"error": "not an open task", "ids": bad}, 409)
            mine = [t for t in usertasks.open_tasks() if t.id in ids and t.kind in usertasks.APP_KINDS]
            if mine:
                if decision not in ("approve", "reject"):
                    return self._json({"error": "this needs yes or no"}, 400)
                try:
                    for t in mine:
                        _finish_job(t, decision == "approve", str(body.get("title", "")).strip()[:settings.TITLE_MAX])
                except (OSError, ValueError, KeyError) as exc:
                    return self._json({"error": f"could not save it ({exc})"}, 500)
                ids = [i for i in ids if i not in {t.id for t in mine}]
                if not ids:
                    return self._json({"ok": True})
            if decision == "always" and any(t.kind != "picture" for t in usertasks.open_tasks() if t.id in ids):
                return self._json({"error": "always is only for pictures of a site"}, 400)
            if answer:
                remember_user_text(answer)  # the user's own words: not masked back to the agent
            for task_id in ids:
                usertasks.decide(task_id, decision, answer)  # the task's own Chopper process applies it within a second
            return self._json({"ok": True})
        if path == "/api/visible":
            page = str(body.get("page", ""))
            if page in _visible:
                _visible[page] = body.get("visible") is True
                _watching()
            return self._json({"ok": True})
        if path == "/api/first-run":  # Try again after a failed download
            first_run.start()
            return self._json(first_run.status())
        if path == "/api/open":
            threading.Thread(target=lock.open_page, daemon=True).start()  # a browser can take seconds to start
            return self._json({"ok": True})
        if path == "/api/confirm":  # a task's own process asks whether the user really clicked
            return self._json({"confirmed": usertasks.confirm(str(body.get("digest", "")))})
        if path == "/api/quit":
            self._json({"ok": True})
            return threading.Thread(target=self.server.shutdown).start()  # main() then ends agents, browser and feeds
        if path == "/api/screens/close":
            return self._json(close_screen(body))
        if path == "/api/teach":
            return self._json(_teach(body))
        if path == "/api/chops/directions":
            text = str(body.get("directions", ""))
            if len(text) > replay_settings().directions_max_chars:
                return self._json({"error": f"at most {replay_settings().directions_max_chars} characters"}, 400)
            try:
                _store().set_directions(str(body.get("slug", "")), text)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 404)
            return self._json({"ok": True})
        if path == "/api/chops/run":  # the user's own click; what a Chop sends still asks
            try:
                if body.get("stop"):
                    form_runs.stop(str(body.get("slug", "")))
                else:
                    form_runs.start(_store(), body, lambda: HUB.poke("chops"))
            except ValueError as exc:  # pydantic's too
                return self._json({"error": "slug and rows are needed" if hasattr(exc, "errors") else str(exc)}, 400)
            return self._json({"ok": True})
        if path == "/api/files/open":  # the user's own click: opens on their screen
            name = str(body.get("name", ""))
            if name not in {p.name for p in _files()}:
                return self._json({"error": "no such file"}, 404)
            open_file(documents.files_dir() / name)
            return self._json({"ok": True})
        if path == "/api/pictures/remove":
            site = str(body.get("site", ""))
            if not pictures.remove(site):
                return self._json({"error": "no such site"}, 404)
            _store().audit("pictures_removed", {"site": site})
            return self._json({"ok": True})
        if path == "/api/extension":
            if body.get("off"):
                bridge.disable()
            elif body.get("accept_risks") is True:
                bridge.enable()
            else:
                return self._json({"error": "read and accept the risks first"}, 400)
            _store().audit("extension_off" if body.get("off") else "extension_risks_accepted", {})
            return self._json({"ok": True})
        if path == "/api/chrome/signin":
            if body.get("done"):
                return self._json(surface.sign_in_done())
            return self._json(surface.sign_in_start(settings.SIGNIN_URL))
        if path == "/api/agents/stop":
            if body.get("all"):
                POOL.stop_all()
                return self._json({"ok": True})
            w = workers.get(str(body.get("id", "")))
            if w is None or w.state in workers.FINAL:
                return self._json({"error": "no such running agent"}, 409)
            workers.save(w.model_copy(update={"stop_requested": True}))  # the pool stops it within a second
            return self._json({"ok": True})
        if path == "/api/demo/chaos" and settings.DEMO_CONFIG:
            cfg = json.loads(Path(settings.DEMO_CONFIG).read_text(encoding="utf-8"))
            cfg["chaos"] = bool(body.get("on"))
            Path(settings.DEMO_CONFIG).write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            return self._json({"chaos": cfg["chaos"]})
        if path == "/api/chat/stop":
            agent = _get_agent(str(body.get("chat") or "c1"), create=False)
            if agent is not None:
                agent.stop()
            return self._json({"ok": True})
        self._json({"error": "not found"}, 404)

    def _take_file(self, body: dict) -> None:
        """A file the user chose for a "file" task: saved under data/uploads/<task>/, its name goes to the agent."""
        task_id = str(body.get("id", ""))
        task = next((t for t in usertasks.open_tasks() if t.id == task_id and t.kind == "file"), None)
        if task is None:
            return self._json({"error": "no open file task with that id"}, 409)
        name = Path(str(body.get("name", ""))).name.strip()
        if not name or Path(name.rstrip(". ")).suffix.lower() in profile_settings().refused_types:
            return self._json({"error": "programs are not allowed; choose a document, a list or a picture"}, 400)
        try:
            data = base64.b64decode(str(body.get("data", "")), validate=True)
        except ValueError:
            return self._json({"error": "data must be base64"}, 400)
        if not data or len(data) > profile_settings().upload_max_mb * 2**20:
            return self._json({"error": "empty or too large"}, 400)
        folder = documents.uploads_dir() / task_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
        usertasks.decide(task_id, "file", str(folder / name))  # the task's process gives it to the agent
        return self._json({"ok": True, "name": name})

    def _to_agent(self, message: str, chat: str) -> None:
        if not message or len(message) > settings.CHAT_MAX_CHARS:
            return self._json({"error": f"message must be 1..{settings.CHAT_MAX_CHARS} chars"}, 400)
        agent = _get_agent(chat)
        if agent is None:
            return self._json({"error": f"no chat {chat!r} (at most {agent_settings().max_chats})"}, 404)
        if agent.busy:
            return self._json({"error": "the agent is still working; wait or stop it"}, 409)
        try:
            surface.ensure_shared()
        except Exception:
            pass  # the agent's own server launches it then
        try:
            remember_user_text(message)
            _restored.discard(chat)
            agent.send(message)
        except OSError as exc:
            return self._json({"error": f"agent could not start: {exc}"}, 500)
        return self._json({"ok": True})

    def do_GET(self) -> None:
        if not self._local():
            return
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path == "/":
            return self._page(query)
        if url.path == "/stream" and not lock.stream_ok((query.get("k") or [""])[0]):
            return self._json({"error": "locked"}, 403)
        if not url.path.startswith("/fonts/") and url.path not in ("/stream", "/api/first-run") and not self._known():
            return
        topic = url.path.removeprefix("/api/")
        if topic in HUB.state and url.path == f"/api/{topic}":
            return self._json(HUB.state[topic]())
        if url.path == "/api/desktops":
            return self._json({"desktops": list_desktops()})
        if url.path == "/api/events":
            return self._events((query.get("page") or [""])[0][:64])
        if url.path == "/api/chat":
            chat = (query.get("chat") or ["c1"])[0]
            agent = _get_agent(chat, create=chat == "c1" and not _chats)  # looking must not add a chat to older ones
            if agent is None:
                return self._json({"agent": "", "busy": False, "events": [], "closed": True})
            since = int(n) if (n := (query.get("since") or ["0"])[0]).isdigit() else 0
            return self._json(_chat_state(chat, agent, since))
        if url.path == "/api/ais":
            return self._json({"ais": catalog.available()})
        if url.path == "/api/connect":
            return self._json({"agents": connect.options()})
        if url.path == "/api/first-run":
            return self._json(first_run.status())
        if url.path == "/api/demo":
            if not settings.DEMO_CONFIG:
                return self._json({"enabled": False})
            cfg = json.loads(Path(settings.DEMO_CONFIG).read_text(encoding="utf-8"))
            return self._json({"enabled": True, "chaos": bool(cfg.get("chaos")), "slug": "order-form",
                               "rows": settings.DEMO_ROWS})
        if url.path.startswith("/fonts/"):
            name = url.path[len("/fonts/"):]
            if _FONT_RE.fullmatch(name) and (FONTS / name).is_file():
                return self._send(200, (FONTS / name).read_bytes(), "font/woff2")
            return self._json({"error": "not found"}, 404)
        if url.path == "/api/vault":
            return self._json({"items": vault_store.list_items()})
        if url.path == "/api/packs":
            try:
                packs = engine.load_all()
            except ValueError as exc:  # pydantic's ValidationError is a ValueError
                return self._json({"packs": [], "error": f"a pack file is invalid: {exc}"})
            return self._json({"packs": [{"name": p.name, "title": p.title, "description": p.description,
                                          "inputs": {k: i.model_dump() for k, i in p.inputs.items()},
                                          "sources": [s.name for s in p.sources], "has_flow": bool(p.flow)}
                                         for p in packs.values()]})
        if url.path == "/api/tasks/look":  # the part of the page a question is about
            task_id = (query.get("id") or [""])[0]
            look = next((t.look for t in usertasks.open_tasks() if t.id == task_id), None)
            try:
                return self._send(200, (usertasks.TASK_DIR / Path(look["file"]).name).read_bytes(), "image/jpeg")
            except (OSError, TypeError):
                return self._json({"error": "no picture"}, 404)
        if url.path == "/browser.jpg":
            key = (query.get("w") or [""])[0]
            try:
                if not _WINDOW_KEY_RE.match(key):
                    raise OSError
                return self._send(200, frame_file(key).read_bytes(), "image/jpeg")
            except OSError:
                return self._json({"error": "no such browser window"}, 404)
        if url.path in ("/api/status", "/stream"):
            desktop = self._desktop_param(query)
            if desktop is None:
                return self._json({"error": "unknown desktop"}, 404)
            feed = get_feed(desktop)
            if url.path == "/api/status":
                return self._json({**_desktop_state(desktop), "ts": feed.ts})
            return self._stream(feed)
        self._json({"error": "not found"}, 404)

    def _page(self, query: dict) -> None:
        if key := (query.get("key") or [""])[0]:
            cookie = lock.redeem(key)
            self.send_response(303)  # the used-up key does not stay in the address
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        if not lock.known(self.headers.get("Cookie")):
            return self._send(403, LOCKED.read_bytes(), "text/html; charset=utf-8")
        self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")

    def _events(self, page: str) -> None:
        """The page's one open connection: everything that changes is sent down it."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        _visible[page] = True
        _watching()
        q = HUB.subscribe()
        try:
            while HUB.subscribed(q) or not q.empty():
                try:
                    message = q.get(timeout=settings.PUSH_BEAT_S)
                except queue.Empty:
                    message = ":\n\n"
                self.wfile.write(message.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            HUB.unsubscribe(q)
            _visible.pop(page, None)
            _watching()

    def _stream(self, feed: Feed) -> None:
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={_BOUNDARY}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(f"--{_BOUNDARY}\r\n".encode("ascii"))
            while feed is not None:
                self._follow(feed)
                time.sleep(settings.LET_GO_S + 2)  # a capture that ended is replaced soon: go on with that one
                with _feeds_lock:
                    after = _feeds.get(feed.desktop)
                feed = after if after is not feed else None
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _follow(self, feed: Feed) -> None:
        with feed.cond:
            feed.clients += 1
        last, again = 0, False
        try:
            while feed.alive:
                with feed.cond:  # a still picture is sent again now and then: that is how a closed page is noticed
                    feed.cond.wait_for(lambda: feed.pictures != last or not feed.alive, timeout=settings.AGAIN_S if again else 5)
                    again = feed.pictures != last  # a browser shows a picture only once the next one comes: without news soon, the same again
                    jpeg, last = feed.jpeg, feed.pictures
                if not jpeg:
                    continue
                self.wfile.write(f"Content-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
                                 + jpeg + f"\r\n--{_BOUNDARY}\r\n".encode("ascii"))
                self.wfile.flush()
        finally:
            with feed.cond:
                feed.clients -= 1
                feed.last_client = time.monotonic()


PAGE = Path(__file__).with_name("static") / "index.html"
LOCKED = PAGE.with_name("locked.html")
FONTS = PAGE.parent / "fonts"  # IBM Plex (SIL OFL 1.1), shipped so the page works offline
_FONT_RE = re.compile(r"[a-z0-9-]+\.woff2")


class _Server(ThreadingHTTPServer):
    request_queue_size = 128  # the standard 5 refuses a page or an agent while the computer is busy

    def server_bind(self) -> None:
        """Without the standard one's look-up of this computer's name: on a Mac it can take half a minute, and the page waits."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def main() -> None:
    ensure_dirs()
    if settings.HOST not in ("127.0.0.1", "localhost", "::1"):
        print(f"warning: viewer bound to {settings.HOST}: other computers can reach it", file=sys.stderr)
    first_run.start()
    if settings.LOCK and bridge.ACCEPTED.exists():  # a probe (lock off) must not point the user's extension at its own folders
        bridge.register()  # this copy's own Python and folders, also after an update
    _restore_chats()
    threading.Thread(target=_reaper, daemon=True).start()
    threading.Thread(target=_adopter, daemon=True, name="chopper-screen-adopter").start()
    threading.Thread(target=_task_notifier, daemon=True, name="chopper-task-notifier").start()
    POOL.parent = _chat_of
    threading.Thread(target=POOL.run, daemon=True, name="chopper-worker-pool").start()
    httpd = _Server((settings.HOST, settings.PORT), Handler)
    threading.Thread(target=HUB.run, daemon=True, name="chopper-push").start()
    for folder, changed in ((LOGS_DIR, _file_changed), (DATA_DIR, _data_changed)):
        threading.Thread(target=watch, args=(folder, changed), daemon=True, name="chopper-watch").start()
    print(f"Chopper runs on port {settings.PORT}; `python -m chopper` opens its page  (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        with _feeds_lock:
            for feed in _feeds.values():
                feed.stop()
        POOL.shutdown()
        surface.sign_in_done()
        for chat in list(_chats):
            _close_chat(chat)
        try:
            surface.shutdown()  # the shared browser, if the Chopper app launched it
        except Exception:
            pass


if __name__ == "__main__":
    main()
