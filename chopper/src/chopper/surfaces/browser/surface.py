"""Browser surface: Python Playwright driven in-process by Chopper.

The agent never sees a page snapshot. Discovery goes through the shared engine
(core/discovery) over the AI aria snapshot; actions take a ref from find_elements,
re-check its role + name against a fresh snapshot, act through `aria-ref=<ref>`,
and report url/title/changed only.

Windows: every task works in its own named window ("main" by default). With the persistent profile, one shared
Chromium serves every window of every Chopper process: the first process to need it launches it with a loopback-only
debugging port (the owner), every window connects to it over CDP. When Chopper's Chrome extension is connected
(bridge.py, B25), a new window is instead a tab in the user's own Chrome, driven the same way. Playwright's sync API is bound to the thread that
started it, so each window has its own thread and its own Playwright connection; windows run in parallel.
"""
from __future__ import annotations

import mimetypes
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import parse_qs, quote, quote_plus, urlparse

from ...core import clips, guard, pictures, usertasks
from ...core.discovery import BrowserTarget, engine
from ...core.errors import ChopperError, Code
from ...core.changes import when_ended
from ...core.paths import DATA_DIR, DOWNLOADS_DIR, LOGS_DIR, WATCHED_FILE, new_run_id
from ...core.privacy import browser_args
from ...core.redaction import get_redactor
from ...core.redaction.layers import _PH_RE
from ...core.result import EVIDENCE_UNPROVEN, Timer, err, ok, stamp
from ...core.settings import browser_settings, guard_settings, screens_settings, search_settings
from . import bridge
from .snapshot import SnapshotSource

RESOLVED_BY = "playwright_ref"
_WHERE_JS = Path(__file__).with_name("where.js").read_text(encoding="utf-8")
WINDOW_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
FRAME_GLOB = "browser_*.jpg"  # live frames, logs/browser_<pid>_<window>.jpg: unredacted pixels, deleted on close


def frame_file(key: str) -> Path:
    return LOGS_DIR / f"browser_{key}.jpg"


def meta_file(key: str) -> Path:
    """{target_id, pid, name, handed, closed_by_user}: lets the Chopper app close a window or take it over."""
    return LOGS_DIR / f"browser_{key}.json"


def _read_meta(key: str) -> dict[str, Any]:
    try:
        return json.loads(meta_file(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_meta(key: str, **fields: Any) -> None:
    out = meta_file(key)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".jtmp")
    tmp.write_text(json.dumps({**_read_meta(key), **fields}), encoding="utf-8")
    os.replace(tmp, out)


def close_target(target_id: str) -> bool:
    """Close one page of the shared browser by target id, whichever Chopper process drives it."""
    port = _port_alive()
    if not port:
        return False
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/close/{target_id}", timeout=5).read()
        return True
    except OSError:
        return False


# -- the shared browser (owner side) --------------------------------------------

_OWNER_EXEC = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chopper-browser-owner")
_OWNER: dict[str, Any] = {}


def _profile() -> Path:
    cfg = browser_settings()
    if cfg.mode == "chrome":
        return Path(cfg.chrome_profile_dir or DATA_DIR / "chrome_profile")
    return Path(cfg.profile_dir or DATA_DIR / "browser_profile")


def chrome_exe() -> str:
    found = browser_settings().find_chrome()
    if found is None:
        raise ChopperError(Code.BROWSER, "Google Chrome not found; install it, set CHOPPER_BROWSER_CHROME_PATH, or use "
                                         "CHOPPER_BROWSER_MODE=chromium")
    return found


def _pdfs_download(profile: Path) -> None:
    """A PDF arrives as a file. In Chrome's viewer its Download button is out of reach: the viewer's parts are not in what a page tells."""
    path = profile / "Default" / "Preferences"
    try:
        prefs = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return  # not ours to repair
    if prefs.get("plugins", {}).get("always_open_pdf_externally"):
        return
    prefs.setdefault("plugins", {})["always_open_pdf_externally"] = True
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".chopper")
    tmp.write_text(json.dumps(prefs, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _launch_chrome(profile: Path) -> None:
    """The user's Google Chrome as a normal process on Chopper's own profile, debugging port on 127.0.0.1. Owner thread."""
    import subprocess

    from ...core.privacy import BROWSER_ARGS, CHROME_ARGS
    args = [chrome_exe(), f"--user-data-dir={profile}", "--remote-debugging-port=0", *BROWSER_ARGS, *CHROME_ARGS]
    if browser_settings().headless:
        args.append("--headless=new")
    quiet = None
    if sys.platform == "win32" and browser_settings().start_minimized:  # its first window would take the user's focus
        quiet = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=7)  # SW_SHOWMINNOACTIVE
    _OWNER["chrome"] = subprocess.Popen([*args, "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        startupinfo=quiet)


_PLAIN: dict[str, Any] = {}  # the uncontrolled Chrome the user signs in with (the Chopper app's process)


def _profile_procs() -> list:
    """Chrome processes running on Chopper's Chrome profile (never the user's own Chrome)."""
    import psutil
    out, needle = [], f"--user-data-dir={_profile()}"
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if (p.info["name"] or "").lower() in ("chrome.exe", "chrome", "google chrome") and needle in " ".join(p.info["cmdline"] or []):
                out.append(p)
        except psutil.Error:
            continue
    return out


def _wait_profile_free(timeout_s: float = 20.0) -> None:
    """Chrome takes a few seconds to exit; a new Chrome on the same profile would hand over to the dying one."""
    deadline = time.monotonic() + timeout_s
    while _profile_procs() and time.monotonic() < deadline:
        time.sleep(0.25)
    for p in _profile_procs():  # still there: it hangs, end it
        try:
            p.kill()
        except Exception:
            pass


def _plain_main() -> Any | None:
    """The plain Chrome's main process. Not the one Chopper started: from an elevated Chopper, Chrome starts itself again
    without admin rights and that first process exits."""
    for p in _profile_procs():
        cmdline = " ".join(p.info["cmdline"])
        if "--type=" not in cmdline and "--remote-debugging-port" not in cmdline:
            return p
    return None


def _controlled_running() -> bool:
    """Is Chopper's own Chrome running on the profile, whether it answers or not?"""
    return any("--remote-debugging-port" in c and "--type=" not in c for c in (" ".join(p.info["cmdline"]) for p in _profile_procs()))


def plain_chrome_open() -> bool:
    if _PLAIN and _plain_main() is None:
        _PLAIN.clear()  # the user closed it
    return bool(_PLAIN)


def sign_in_start(url: str) -> dict[str, Any]:
    """Chrome mode: close Chopper's controlled Chrome and open the same profile in a plain Chrome, not remote-controlled,
    so Google sees a normal browser while the user signs in. Chopper reopens it under control on its next action."""
    import subprocess

    from ...core.privacy import CHROME_ARGS
    cfg = browser_settings()
    if cfg.mode != "chrome" or not cfg.persistent:
        return err(Code.POLICY, "sign-in without Chopper is for Chrome mode (CHOPPER_BROWSER_MODE=chrome)")
    if plain_chrome_open():
        return ok({"open": True})
    if _port_alive():  # any process may ask Chrome to quit through its debugging port
        try:
            _OWNER_EXEC.submit(_chrome_call, lambda b: b.new_browser_cdp_session().send("Browser.close")).result(timeout=30)
        except Exception:
            pass
    _wait_profile_free()
    profile = _profile()
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "DevToolsActivePort").unlink(missing_ok=True)
    subprocess.Popen([chrome_exe(), f"--user-data-dir={profile}", *CHROME_ARGS[:4], url],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + browser_settings().plain_start_s
    while (main := _plain_main()) is None:
        if time.monotonic() > deadline:
            return err(Code.BROWSER, "Chrome did not start for signing in")
        time.sleep(0.25)
    _PLAIN["open"] = True
    return ok({"open": True, "pid": main.pid})


def sign_in_done() -> dict[str, Any]:
    """Close the plain Chrome gracefully (as if its window were closed), so the profile is free for Chopper again."""
    import subprocess

    main = _plain_main() if _PLAIN else None
    _PLAIN.clear()
    if main is None:
        return ok({"closed": True})
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(main.pid)], capture_output=True)  # WM_CLOSE: Chrome saves and quits
    else:
        main.terminate()  # SIGTERM does the same there
    _wait_profile_free()
    return ok({"closed": True})


def _chrome_call(fn: Callable[[Any], None]) -> None:
    """A short CDP connection to the owner's Chrome (owner thread; Chrome mode keeps no Playwright of its own)."""
    from playwright.sync_api import sync_playwright

    port = _port_alive()
    if port is None:
        return
    with sync_playwright() as pw:
        fn(_connect(pw, port))


def _arriving() -> Path:
    """Where the shared browser puts files that are still arriving. It has one such folder, set by whoever connected last, so
    every connection must name the same one: with folders of their own, all windows but the last saved empty files."""
    return _profile() / "chopper_arriving"


def _connect(pw, port: str):
    return pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", artifacts_dir=str(_arriving()), is_local=True)


def _keep_saving(w: _Window) -> None:
    """Any window that disconnects puts the shared browser's folder back to the user's own Downloads: name ours again. A file
    that starts in the moment between is fetched from there, see _landed."""
    if w.browser is None or w.extension or not browser_settings().persistent:
        return
    try:
        if w.saver is None:
            w.saver = w.browser.new_browser_cdp_session()
            w.saver.on("Browser.downloadWillBegin", lambda e: w.began.update({e["guid"]: (e["url"], e["suggestedFilename"])}))
            w.saver.on("Browser.downloadProgress", lambda e: w.landed.update({w.began.get(e["guid"]): e["filePath"]})
                       if e["state"] == "completed" and Path(e.get("filePath") or _arriving() / "x").parent != _arriving() else None)
        w.saver.send("Browser.setDownloadBehavior", {"behavior": "allowAndName", "downloadPath": str(_arriving()),
                                                     "eventsEnabled": True})
    except Exception:
        w.saver = None  # the browser is going away; what follows says so


def _launch_opts() -> dict[str, Any]:
    cfg = browser_settings()
    return dict(channel=cfg.channel or ("chromium" if cfg.headless else None), headless=cfg.headless,
                args=browser_args(cfg.edge_block_hosts if cfg.channel == "msedge" else ()))


def _port_alive() -> str | None:
    try:
        port = (_profile() / "DevToolsActivePort").read_text(encoding="utf-8").split()[0]
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=browser_settings().answer_timeout_s).read()
        return port
    except (OSError, IndexError, ValueError):
        return None


def _endpoint() -> str:
    """Port of the shared browser; launches it (this process becomes the owner) when none answers. Owner thread."""
    if port := _port_alive():
        return port
    from playwright.sync_api import sync_playwright

    if browser_settings().mode == "chrome":
        profile = _profile()
        profile.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + browser_settings().start_timeout_s
        while _controlled_running():  # started by another process a moment ago, too busy to answer, or closing
            if port := _port_alive():
                return port
            if time.monotonic() > deadline:  # its file stays: a second Chrome would only hand over to it and its port would be lost
                raise ChopperError(Code.BROWSER, "Chopper's Chrome is open but does not answer, the computer may be too busy; "
                                                 "wait a little and try again, do not close it", profile=str(profile))
            time.sleep(0.25)
        (profile / "DevToolsActivePort").unlink(missing_ok=True)
        _pdfs_download(profile)
        _launch_chrome(profile)
        deadline = time.monotonic() + browser_settings().start_timeout_s
        while time.monotonic() < deadline:
            if port := _port_alive():
                if not browser_settings().headless:  # Chrome's start window stays as the owner's anchor, put away
                    _chrome_call(lambda b: [_set_window(p, "minimized") for c in b.contexts for p in c.pages[:1]])
                return port
            time.sleep(0.25)
        raise ChopperError(Code.BROWSER, "Chrome started but its debugging port did not answer; is another Chopper "
                                         "Chrome open on the same profile?", profile=str(profile))
    if "pw" not in _OWNER:  # one Playwright per owner thread; a second one in the same thread is refused
        _OWNER["pw"] = sync_playwright().start()
    stale = _OWNER.pop("context", None)  # the browser went away (the user closed it): forget it, launch again
    if stale is not None:
        try:
            stale.close()
        except Exception:
            pass
    profile = _profile()
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "DevToolsActivePort").unlink(missing_ok=True)
    _pdfs_download(profile)
    opts = _launch_opts()
    opts["args"] = [*opts["args"], "--remote-debugging-port=0"]  # binds 127.0.0.1 only
    try:
        context = _OWNER["pw"].chromium.launch_persistent_context(str(profile), accept_downloads=True, downloads_path=str(_arriving()), **opts)
    except Exception:
        for _ in range(40):  # another process launched it at the same moment: use theirs
            if port := _port_alive():
                return port
            time.sleep(0.25)
        raise
    _OWNER["context"] = context
    threading.Thread(target=_owner_pump, args=(context,), daemon=True, name="chopper-browser-owner-pump").start()
    if not browser_settings().headless and context.pages:
        try:
            _set_window(context.pages[0], "minimized")  # the launch window stays as the owner's blank anchor
        except Exception:
            pass
    for _ in range(40):
        if port := _port_alive():
            return port
        time.sleep(0.25)
    raise ChopperError(Code.BROWSER, "shared browser started but its debugging port did not answer")


def _owner_pump(context) -> None:
    """The owner's connection gets events for every window; sync Playwright only reads them during a call, and an
    unread backlog stalls its driver, which then never releases new windows (seen at the 3rd-4th window). Keep reading."""
    while _OWNER.get("context") is context:
        try:
            _OWNER_EXEC.submit(context.cookies, "http://127.0.0.1/").result(timeout=30)
        except Exception:
            pass
        time.sleep(browser_settings().owner_pump_s)


def ensure_shared() -> None:
    """Make this process the shared browser's owner if none runs yet (the Chopper app does this before agents start)."""
    if browser_settings().persistent and bridge.status() is None:
        _OWNER_EXEC.submit(_endpoint).result(timeout=browser_settings().op_timeout_s)


def _close_owner() -> None:
    proc = _OWNER.pop("chrome", None)
    if proc is not None:  # Chrome mode: ask Chrome to quit cleanly (no "restore pages" next time), then make sure
        try:
            _chrome_call(lambda b: b.new_browser_cdp_session().send("Browser.close"))
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    for name in ("context", "pw"):
        obj = _OWNER.pop(name, None)
        try:
            if obj is not None:
                obj.stop() if name == "pw" else obj.close()
        except Exception:
            pass


# -- windows ----------------------------------------------------------------------

class _Window:
    def __init__(self, name: str) -> None:
        self.name = name
        self.key = f"{os.getpid()}_{name}"
        self.exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"chopper-browser-{name}")
        self.run_id = new_run_id("browser")
        self.pw = self.browser = self.context = self.page = None
        self.before: list[Any] = []  # the tabs it came from: a click opened the tab it is in now
        self.popups: list[Any] = []  # tabs its page opened and nobody has looked at yet
        self.wanted: list[str] = []  # addresses its page wanted to open in a new tab, caught before Chrome did
        self.downloads: list[str] = []
        self.sends_asked: dict[tuple[str, str], str] = {}  # (host, path) of a blocked form -> the task asking about it
        self.marking: Any = None  # Chrome's own mark on what the user is asked about, while the window is up
        self.saving: set[Any] = set()  # downloads that have started and are not in the folder yet
        self.arrived: set[Any] = set()  # downloads already saved: a new tab's come through two listeners
        self.began: dict[str, tuple[str, str]] = {}  # download id -> its address and name, of every window
        self.landed: dict[Any, str] = {}  # address and name -> a finished file that Chrome put elsewhere
        self.saver = None  # the browser session that names the folder for arriving files
        self.loading: set[Any] = set()  # requests its page still waits for
        self.sending: set[Any] = set()  # what its page is sending right now, e.g. a form being saved
        self.allow_post_until = 0.0  # an approved action's own form send (one) passes the network backstop until then
        self.acted = 0.0  # when Chopper last did something in its page
        self.user_control = False  # the user has the window up for a task: everything they send is theirs
        self.finished = False  # an extension tab of a finished job, still open until the user answers
        self.extension = False  # a tab in the user's Chrome, through Chopper's extension
        self.site = ""  # the site it is on, see _site
        self.apart = False  # a second window on its site, opened for a reason (or by a replay): never reused
        self.filled = False  # something was typed or chosen in the page and not sent yet
        self.typed: tuple[str, str, str] | None = None  # the last text field: its ref, the page's address, its name
        self.tab = usertasks.current_batch() is not None  # a run of a batch, or a second page on a site: a tab of the put-away window they share
        self.asking = False  # its last action became a question for the user: the page waits as it is
        self.stuck: Any = None  # a call that did not end in time and may still be running on its thread
        self.crashed: Any = None  # the page whose tab crashed
        self.adopt_tid: str | None = None  # the Chopper app taking over a window another process let go

    @property
    def graph_key(self) -> str:
        return f"browser:{self.name}"

    @property
    def open(self) -> bool:
        return any(p is not None and not p.is_closed() for p in (self.page, *self.before))


_WINDOWS: dict[str, _Window] = {}
_HANDED: list[str] = []  # keys of windows left open since the last finish_job


class _Pictures:
    """What the user answered about pictures for this job: every window of this agent, until its last one is closed."""
    def __init__(self) -> None:
        self.allowed: set[str] = set()
        self.refused: set[str] = set()
        self.tasks: dict[str, str] = {}  # site -> the task asking about it
        self.lock = threading.Lock()


_PICTURES = _Pictures()
_WLOCK = threading.Lock()


def _window(name: str, create: bool) -> _Window:
    if not WINDOW_RE.match(name or ""):
        raise ChopperError(Code.POLICY, "window must be 1-40 letters, digits, '_' or '-'", window=name)
    old = _WINDOWS.get(name)
    if old is not None and _read_meta(old.key).get("closed_by_user"):  # before Playwright notices the page is gone
        close(name, handover=False)
        if old.finished:  # closed with the last job's windows: nothing the agent has to ask about
            return _window(name, create)
        raise ChopperError(Code.BROWSER, f"the user closed or stopped window '{name}'; ask before opening it again (the next "
                                         "browser_navigate opens a new one)")
    if create and old is not None and old.page is not None and not old.open:
        close(name, handover=False)  # the user closed it (or the browser went away): open it again on a fresh thread
    with _WLOCK:
        w = _WINDOWS.get(name)
        if w is None and create:
            w = _WINDOWS[name] = _Window(name)
    if w is None:
        raise ChopperError(Code.BROWSER, f"no browser window '{name}'; open it with browser_navigate(window='{name}')",
                           open_windows=sorted(_WINDOWS))
    return w


def _run(name: str, fn: Callable[[_Window], dict[str, Any]], create: bool = False) -> dict[str, Any]:
    """Run fn on the window's own thread; ChopperError -> error envelope."""
    try:
        w = _window(name, create)
    except ChopperError as exc:
        return err(exc.code, exc.message, exc.details)

    if _stuck(w):  # it would wait behind that call for as long again
        return err(Code.TIMEOUT, "this window is still busy with a call that did not end; close it with browser_close, or try again later",
                   {"window": name})

    def wrapped():
        with Timer() as t:
            try:
                try:
                    result = fn(w)
                except Exception as exc:
                    if "crashed" in str(exc) and w.page is not None and not isinstance(exc, ChopperError):
                        w.crashed = w.page  # met before its event arrived
                        _crashed(w)
                    raise
            except ChopperError as exc:
                result = err(exc.code, exc.message, exc.details)
            except Exception as exc:
                result = err(Code.BROWSER, f"{type(exc).__name__}: {exc}")
        return stamp(result, duration_ms=t.ms, run_id=w.run_id)

    try:
        call = w.exec.submit(wrapped)
        return call.result(timeout=browser_settings().op_timeout_s)
    except FutureTimeout:
        w.stuck = call
        return err(Code.TIMEOUT, "browser operation timed out", {"timeout_s": browser_settings().op_timeout_s})
    except RuntimeError:  # the window was closed meanwhile
        return err(Code.BROWSER, f"browser window '{name}' was closed")


def _stuck(w: _Window) -> bool:
    return w.stuck is not None and not w.stuck.done()


def _set_window(page, state: str) -> str:
    """CDP window state ("minimized" / "normal") of a real window; returns the state read back."""
    cdp = page.context.new_cdp_session(page)
    try:
        wid = cdp.send("Browser.getWindowForTarget")["windowId"]
        cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": state}})
        return cdp.send("Browser.getWindowBounds", {"windowId": wid})["bounds"]["windowState"]
    finally:
        cdp.detach()


def _target_id(context, page) -> str | None:
    try:
        cdp = context.new_cdp_session(page)
        try:
            return cdp.send("Target.getTargetInfo")["targetInfo"]["targetId"]
        finally:
            cdp.detach()
    except Exception:
        return None


def _new_os_window(w: _Window):
    """A separate OS window in the shared browser, or for a run of a batch and a second page on a site a tab in the background of one put away. Every
    connection sees every new page: take ours by target id.
    shortcut: Chrome puts such a tab into the window it used last (its start window, unless another was up since); it offers no
    way to name one without bringing it up."""
    cdp = w.browser.new_browser_cdp_session()
    try:
        if w.tab and _quiet():
            page = _find_page(w, cdp.send("Target.createTarget", {"url": "about:blank", "background": True})["targetId"])
            own = w.context.new_cdp_session(page)
            up = _user_window(own)
            own.detach()
            if not up or _reviewed():
                return page
            page.close()  # the user is working in that window
            w.tab = False
        tid = cdp.send("Target.createTarget", {"url": "about:blank", "newWindow": True, "windowState":
                                               "minimized" if browser_settings().start_minimized else "normal"})["targetId"]
    finally:
        cdp.detach()
    return _find_page(w, tid)


def _reviewed(but: _Window | None = None) -> bool:
    """The user has the shared window up for a question about one of its tabs."""
    return any(x.tab and x.user_control and x is not but for x in list(_WINDOWS.values()))


def _find_page(w: _Window, tid: str):
    for _ in range(40):
        page = next((p for p in w.context.pages if _target_id(w.context, p) == tid), None)
        if page:
            return page
        try:
            w.context.wait_for_event("page", timeout=250)
        except Exception:
            pass
    raise ChopperError(Code.BROWSER, "new browser window did not appear")


def _open(w: _Window) -> None:
    from playwright.sync_api import sync_playwright

    cfg = browser_settings()
    if w.pw is None:
        w.pw = sync_playwright().start()
    url = bridge.endpoint(w.key) if cfg.persistent and not w.adopt_tid else None
    w.extension = url is not None
    if url:
        w.browser = w.pw.chromium.connect_over_cdp(url)
        w.context = w.browser.contexts[0]
        w.page = w.context.pages[0]
        _write_meta(w.key, extension=True, pid=os.getpid(), name=w.name)
    elif cfg.persistent:
        port = _OWNER_EXEC.submit(_endpoint).result(timeout=cfg.op_timeout_s)
        w.browser = _connect(w.pw, port)
        w.context = w.browser.contexts[0]
        w.page = (_find_page(w, w.adopt_tid) if w.adopt_tid else
                  w.context.new_page() if cfg.headless else _new_os_window(w))
        _write_meta(w.key, target_id=_target_id(w.context, w.page), pid=os.getpid(), name=w.name,
                    adopted=bool(w.adopt_tid))
    else:  # private Playwright Chromium per window (probes): nothing shared, nothing kept, whatever the mode
        w.browser = w.pw.chromium.launch(**_launch_opts())
        w.context = w.browser.new_context(accept_downloads=True)
        w.page = w.context.new_page()
    _watch(w, w.page)
    if not cfg.headless and cfg.start_minimized and not w.adopt_tid and not w.extension and not w.tab:  # a tab opens in the background
        _set_window(w.page, "minimized")
    _show_live(w)


# A form sent into a new tab would leave before the backstop watches that tab: it is sent in this one, where it is held.
_FORMS_STAY_JS = """(() => {
  if (window.__chopperForms) return;
  window.__chopperForms = true;
  const stay = (f, by) => {
    const t = by?.formTarget || f.target, post = (by?.formMethod || f.method) === 'post';
    if (!post || !t || /^_(self|parent|top)$/i.test(t) || [...document.querySelectorAll('iframe,frame')].some(x => x.name === t)) return;
    f.removeAttribute('target');
    by?.removeAttribute('formtarget');
  };
  const submit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () { stay(this); return submit.call(this); };
  addEventListener('submit', e => stay(e.target, e.submitter), true);
})()"""


# Chrome comes to the front for every new tab, over the user's work. So for some seconds after an action of Chopper's in a
# window that is put away, the page's new tab is only noted, and _follow opens it in a minimized window.
# shortcut: a page that stops the click from bubbling still opens its tab itself; a site that must talk to the tab it
# opened gets a stand-in. Both work normally while the user has the window up.
_NEW_TABS_JS = """(() => {
  if (window.__chopperTabs) return;
  window.__chopperTabs = true;
  const acts = () => (window.__chopperActs || 0) > Date.now();
  const elsewhere = t => !!t && !/^_(self|parent|top)$/i.test(t) && ![...document.querySelectorAll('iframe,frame')].some(x => x.name === t);
  const want = u => {
    try { u = new URL(u, document.baseURI).href; } catch (e) { return; }
    if (/^https?:/.test(u)) window.__chopperOpen(u);
  };
  addEventListener('click', e => {
    if (e.defaultPrevented || !acts()) return;
    const a = e.composedPath().find(n => n.tagName === 'A' || n.tagName === 'AREA');
    if (!a || !a.href || a.hasAttribute('download') || !/^https?:/.test(a.href) || !elsewhere(a.target)) return;
    e.preventDefault();
    want(a.href);
  });
  const open = window.open;
  window.open = function (url, name, ...rest) {
    if (!acts() || !elsewhere(name || '_blank')) return open.call(this, url, name, ...rest);
    if (url) want(url);
    const place = {assign: want, replace: want, set href(u) { want(u); }, get href() { return url || 'about:blank'; }};
    return {closed: false, opener: null, focus() {}, blur() {}, postMessage() {}, close() { this.closed = true; },
            get location() { return place; }, set location(u) { want(u); }};
  };
})()"""


def _quiet() -> bool:
    """Windows here are real and put away: nothing Chopper does may bring one up."""
    cfg = browser_settings()
    return cfg.persistent and not cfg.headless and cfg.start_minimized


def _acting(w: _Window, page, target=None) -> None:
    """Before every action: new tabs of the frame it happens in are caught, unless the user has the window up."""
    w.acted, w.asking = time.monotonic(), False
    if not _quiet() or w.extension or w.user_control or _up(w, page):
        return
    (target or page).evaluate(f"() => {{ window.__chopperActs = Date.now() + {browser_settings().new_tab_wait_s * 1000:.0f} }}")


def _watch(w: _Window, page) -> None:
    """Everything a tab of this window needs from the start, also one that a click opened."""
    cfg = browser_settings()
    page.set_default_timeout(cfg.action_timeout_ms)
    page.set_default_navigation_timeout(cfg.nav_timeout_ms)
    page.on("download", lambda d: _on_download(w, d))
    page.on("popup", lambda p: _new_tab(w, p))
    page.on("crash", lambda *_: setattr(w, "crashed", page))
    page.on("request", lambda r: (w.loading.add(r), r.method in ("GET", "HEAD") or w.sending.add(r)))
    page.on("requestfinished", lambda r: (w.loading.discard(r), w.sending.discard(r)))
    page.on("requestfailed", lambda r: w.sending.discard(r))
    # a page load that breaks off is often a download, whose own event comes later: that one keeps the full wait
    page.on("requestfailed", lambda r: None if r.is_navigation_request() else w.loading.discard(r))
    if guard_settings().enabled and guard_settings().network_backstop:
        _backstop(w, page)
        page.add_init_script(_FORMS_STAY_JS)
        page.evaluate(_FORMS_STAY_JS)
    if _quiet() and not w.extension:
        page.expose_binding("__chopperOpen", lambda _source, url: w.wanted.append(str(url)))
        page.add_init_script(_NEW_TABS_JS)
        page.evaluate(_NEW_TABS_JS)


def _show_live(w: _Window) -> None:
    threading.Thread(target=_live, args=(w, w.page), daemon=True, name=f"chopper-browser-live-{w.name}").start()


def _new_tab(w: _Window, page) -> None:
    """Playwright's event for a tab the page opened. Only noted: a Playwright call in here would deadlock."""
    page.on("download", lambda d: _on_download(w, d))
    w.popups.append(page)


def _switch(w: _Window, page) -> None:
    w.page = page
    if browser_settings().persistent and not w.extension:  # the app closes and takes over the tab named here
        _write_meta(w.key, target_id=_target_id(w.context, page))
    _show_live(w)


def _follow(w: _Window) -> None:
    """Work goes on in the tab the page opened; when that one closes (a sign-in window), in the one before."""
    while w.wanted:
        url = w.wanted.pop(0)
        if w.wanted or _own_app(url):  # several at once: the last one counts, as with real tabs
            continue
        page = _new_os_window(w)
        _watch(w, page)
        had = len(w.downloads)
        try:
            page.goto(url, wait_until=browser_settings().wait_until)
        except Exception as exc:
            if "Download is starting" in str(exc):
                _await_file(w, page)
            else:
                page.wait_for_timeout(200)  # a download's event can come just after
            _files_in(w, page)
            if len(w.downloads) > had:
                page.close()  # only a file came
                continue
        w.before.append(w.page)
        _switch(w, page)
    while w.popups:
        page = w.popups.pop(0)
        if page.is_closed():
            continue
        up = w.user_control or not w.page.is_closed() and _up(w, w.page)
        try:
            _watch(w, page)
            if _quiet() and not w.extension and not up:
                _set_window(page, "minimized")
        except Exception:
            if page.is_closed():
                continue
            raise
        w.before.append(w.page)
        _switch(w, page)
    if w.page is not None and w.page.is_closed():
        while w.before:
            page = w.before.pop()
            if not page.is_closed():
                return _switch(w, page)


def _first_tab(w: _Window) -> None:
    """A new address starts from the window's first tab; those opened since are closed."""
    _follow(w)
    tabs = [p for p in (*w.before, w.page) if p is not None and not p.is_closed()]
    if len(tabs) > 1:
        w.before = []
        _switch(w, tabs[0])
        for page in tabs[1:]:
            page.close()


def _up(w: _Window, page) -> bool:
    cfg = browser_settings()
    if w.extension or w.tab or not cfg.persistent or cfg.headless:  # a shared window that is up is so for one of its tabs, see user_control
        return False
    cdp = w.context.new_cdp_session(page)
    try:
        return _user_window(cdp)
    finally:
        cdp.detach()


def _user_window(cdp) -> bool:
    """Chopper keeps its windows minimized; one the user has restored is theirs, and what they send in it is theirs."""
    cfg = browser_settings()
    if cfg.headless or not cfg.start_minimized:
        return False
    try:
        wid = cdp.send("Browser.getWindowForTarget")["windowId"]
        state = cdp.send("Browser.getWindowBounds", {"windowId": wid})["bounds"]["windowState"]
        # On a Mac a minimized window as large as the screen also says "maximized": not proof that the user has it up.
        # shortcut: one they restored themselves at that size counts as put away, so its form asks first.
        return state != "minimized" and not (state == "maximized" and sys.platform == "darwin")
    except Exception:
        return False


def _backstop(w: _Window, page) -> None:
    """Network guardrail: only whole-page loads (resourceType Document) are paused, so sub-resources are not slowed;
    a page sending a form (a non-GET page load) that no approval covered is blocked and becomes a review task.
    shortcut: JavaScript fetch/XHR sends are not caught here; the element checks in core/guard.py cover the buttons."""
    cdp = w.context.new_cdp_session(page)
    main = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]

    def paused(ev: dict[str, Any]) -> None:
        req, rid = ev["request"], ev["requestId"]
        host = (urlparse(req["url"]).hostname or "").lower()
        trusted = any(host == t or host.endswith("." + t) for t in guard_settings().trusted_sites)
        sent_to = urlparse(req["url"])
        if req["method"] != "GET" and f"{sent_to.netloc}{sent_to.path}".rstrip("/") in guard_settings().tracker_sends:
            cdp.send("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"})
            return
        if req["method"] != "GET" and time.monotonic() < w.allow_post_until:
            w.allow_post_until = 0.0  # one approval lets through its own form send only
            cdp.send("Fetch.continueRequest", {"requestId": rid})
            return
        if req["method"] == "GET" or trusted or w.user_control or not guard_settings().enabled or not w.tab and _user_window(cdp):
            cdp.send("Fetch.continueRequest", {"requestId": rid})
            return
        cdp.send("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"})
        if ev.get("frameId") != main and time.monotonic() - w.acted > guard_settings().allow_s:
            return  # a widget inside the page (a login button of another site) sent it by itself: blocked, nothing to decide
        same = w.sends_asked.get((host, sent_to.path))
        if same and (task := usertasks.get(same)) and task.state not in usertasks.FINAL:
            return  # the page tries again while the user still has the question
        w.sends_asked[(host, sent_to.path)] = user_task(
            w, "review", f"the page tried to send a form to {host} without your approval; review it in the "
                         "browser and send it yourself if you want", {"url": req["url"], "method": req["method"]}).id

    cdp.on("Fetch.requestPaused", paused)
    cdp.send("Fetch.enable", {"patterns": [{"resourceType": "Document", "requestStage": "Request"}]})

def _in_use(w: _Window) -> None:
    """The agent goes on in a tab of its finished job: it is no longer one of those the user is asked to close."""
    if w.finished:
        w.finished = False
        _write_meta(w.key, finished=False)


def _crashed(w: _Window) -> None:
    """A crashed tab stays "open" but answers nothing for good: drop it; browser_navigate then opens a fresh one."""
    if w.crashed is not None and w.crashed is w.page:
        w.crashed = None
        _drop_connection(w)
        raise ChopperError(Code.BROWSER, f"the page in window '{w.name}' crashed (often the computer is short of memory); what was typed there is "
                           "gone. Call browser_navigate again", opening=True)


def _page(w: _Window):
    _in_use(w)
    _crashed(w)
    _follow(w)
    if w.page is not None and not w.page.is_closed():
        return w.page
    try:
        _open(w)
    except ChopperError:
        raise
    except Exception as exc:  # a Playwright cannot restart on its own thread: the next browser_navigate gets a fresh one
        _drop_connection(w)
        if "shared libraries" in str(exc) or "install-deps" in str(exc):  # a bare Linux; trying again would not help
            raise ChopperError(Code.BROWSER, "the browser cannot start: this computer lacks system libraries it needs. Tell the user to run once: "
                               f"sudo {sys.executable} -m playwright install-deps chromium") from exc
        raise ChopperError(Code.BROWSER, f"browser window '{w.name}' lost its browser; call browser_navigate again",
                           cause=f"{type(exc).__name__}: {exc}", opening=True) from exc
    return w.page


def _require_page(w: _Window):
    _in_use(w)
    _crashed(w)
    _follow(w)
    if w.page is None or w.page.is_closed():
        raise ChopperError(Code.BROWSER, f"window '{w.name}' has no open page; call browser_navigate first")
    if _own_app(w.page.url):
        raise ChopperError(Code.POLICY, "this is the Chopper app itself: only the user works in it")
    _keep_saving(w)
    return w.page


def _own_app(url: str) -> bool:
    """The Chopper app's address: an agent that could click there could approve its own requests."""
    from ...viewer.settings import PORT
    parts = urlparse(url)
    try:
        return parts.port == PORT and ((parts.hostname or "") == "localhost" or (parts.hostname or "").startswith("127."))
    except ValueError:
        return False


def _drop_connection(w: _Window, keep_page: bool = False) -> None:
    if w.tab and w.user_control and w.page is not None and not w.page.is_closed():
        try:
            _raise(w, "minimized")  # its window has other tabs and stays: put it away again
        except Exception:
            pass
    # over CDP, browser.close() only disconnects: a kept page stays open in the shared browser
    for obj, how in (*((p, "close") for p in (*w.before, *w.popups)), (None if keep_page else w.page, "close"), (w.browser, "close"), (w.pw, "stop")):
        try:
            if obj is not None:
                getattr(obj, how)()
        except Exception:
            pass
    w.pw = w.browser = w.context = w.page = w.saver = None
    w.before, w.popups, w.wanted = [], [], []


def _landed(w: _Window, download) -> Path | None:
    """The finished file, when Chrome did not put it into our folder (see _keep_saving)."""
    what = (download.url, download.suggested_filename)
    for _ in range(20):
        if w.saver is None or what in w.landed:
            break
        w.saver.send("Browser.getVersion")  # reads the browser's messages meanwhile
        time.sleep(0.05)
    path = w.landed.pop(what, None)
    return Path(path) if path and Path(path).is_file() else None


def _on_download(w: _Window, download) -> None:
    if download in w.arrived:
        return
    w.arrived.add(download)
    w.saving.add(download)
    try:
        dest = DOWNLOADS_DIR / Path(download.suggested_filename).name
        DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
        download.save_as(dest)
        if not dest.stat().st_size and (path := _landed(w, download)):
            shutil.move(path, dest)
        w.downloads.append(str(dest))
    finally:
        w.saving.discard(download)
    try:
        download.delete()
    except Exception:
        pass  # only the copy in the folder for arriving files


def _snap(w: _Window, timeout: float | None = None) -> None:
    if w.page is None or w.page.is_closed():
        return
    out = frame_file(w.key)
    tmp = out.with_suffix(".tmp")
    tmp.write_bytes(w.page.screenshot(type="jpeg", quality=60, timeout=timeout))
    os.replace(tmp, out)


def watched() -> bool:
    """Someone has the Chopper app's page in front of them: the app's pid is in the file, or it was asked for a moment ago."""
    import psutil

    try:
        if time.time() - WATCHED_FILE.stat().st_mtime < browser_settings().live_watch_s:
            return True
        pid = WATCHED_FILE.read_text()
        return bool(pid) and psutil.pid_exists(int(pid))
    except (OSError, ValueError):
        return False


def _live(w: _Window, page) -> None:
    """Viewer feed on the window's thread, between actions. Each tick also lets the window's connection read its
    events (see _owner_pump), so it runs even with the live view off."""
    fps = browser_settings().live_fps
    period = 1 / fps if fps > 0 else 1.0
    while w.page is page and not page.is_closed():
        try:
            w.exec.submit(_keep_saving, w).result(timeout=browser_settings().op_timeout_s)
            w.exec.submit(w.context.cookies, "http://127.0.0.1/").result(timeout=browser_settings().op_timeout_s)
            if fps > 0 and watched() and w.tab and w.asking and frame_file(w.key).exists():
                os.utime(frame_file(w.key))  # one of many waiting for the user: its last picture still holds
            elif fps > 0 and watched():
                w.exec.submit(_snap, w).result(timeout=browser_settings().op_timeout_s)
        except RuntimeError:
            return  # window closed or interpreter exit
        except Exception:
            pass  # a frame is best effort; the page may be navigating
        time.sleep(period)
    try:
        w.exec.submit(_forget_closed, w, page).result(timeout=browser_settings().op_timeout_s)
    except Exception:
        pass  # the window was closed through Chopper, which removes its files itself


def _forget_closed(w: _Window, page) -> None:
    """The user closed the window itself, or all of Chrome: nothing is left to show. Runs on the window's thread, so a
    window opened again under the same name keeps its files."""
    if w.page is not page or w.open:
        return
    frame_file(w.key).unlink(missing_ok=True)
    if not _read_meta(w.key).get("closed_by_user"):  # the agent still has to be told about that one
        meta_file(w.key).unlink(missing_ok=True)


def _source(w: _Window, page) -> SnapshotSource:
    vp = page.viewport_size or {}
    return SnapshotSource(page.aria_snapshot(mode="ai", boxes=True), page.title(), vp.get("height"), key=w.graph_key)


def _loaded(w: _Window, page) -> bool:
    """Until the page has loaded, at most nav_timeout_ms; False when its content is there but some image or ad never came
    (slow_parts_ms). Its live picture goes on: one slow image kept it still for 10 s."""
    from playwright.sync_api import TimeoutError as Slow

    cfg = browser_settings()
    if cfg.wait_until == "commit":
        return True
    end, there = time.monotonic() + cfg.nav_timeout_ms / 1000, False
    while True:
        left = (end - time.monotonic()) * 1000
        try:
            page.wait_for_load_state(cfg.wait_until, timeout=max(1, min(left, cfg.load_look_ms)))
            return True
        except Slow:
            if there and left <= cfg.load_look_ms:
                return False
            if left <= cfg.load_look_ms:
                raise
        if not there:
            try:
                page.wait_for_load_state("domcontentloaded", timeout=1)
                there, end = True, min(end, time.monotonic() + cfg.slow_parts_ms / 1000)
            except Slow:
                pass
        if w.page is page and cfg.live_fps > 0 and watched():
            try:
                _snap(w, timeout=cfg.load_look_ms)
            except Exception:
                pass  # best effort, as in _live


def _settle(w: _Window, page, waited: bool = False) -> None:
    """Until the page stands still and loads nothing, at most settle_ms. waited: the page had its time to load."""
    cfg = browser_settings()
    try:
        waited or _loaded(w, page)
    except Exception:
        pass  # a click that does not navigate leaves the state as-is
    end = time.monotonic() + cfg.settle_ms / 1000
    blank = page.url in ("", "about:blank")  # a new tab whose address or file is still to come
    while (left := end - time.monotonic()) > 0:
        try:
            if page.evaluate(_QUIET_JS) >= cfg.quiet_ms and not w.loading and not blank:
                page.evaluate("() => { window.__chopperQuiet?.stop(); delete window.__chopperQuiet; }")
                break
        except Exception:
            if page.is_closed():
                return  # else the page is being replaced: the new one is looked at
        _keep_saving(w)
        page.wait_for_timeout(min(left * 1000, 30))
    w.loading.clear()  # the next action waits for its own requests only


# How long the page has stood still. Counted by the page's own changes: timers run late in a tab that is not in front.
_QUIET_JS = """() => {
  let q = window.__chopperQuiet;
  if (!q) {
    q = window.__chopperQuiet = {at: performance.now()};
    const o = new MutationObserver(() => { q.at = performance.now(); });
    o.observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
    q.stop = () => o.disconnect();
  }
  return performance.now() - q.at;
}"""


def _checked_locator(w: _Window, page, ref: str, action: str | None, reading: bool = False):
    """Fresh snapshot; ref must still exist with the same role + name and support action (None = any)."""
    old = engine.known(w.graph_key, ref)
    if old is None:
        raise ChopperError(Code.BROWSER, "unknown ref; call find_elements first", ref=ref, window=w.name)
    was = engine.GRAPHS.get(w.graph_key, {})
    graph, _ = engine.build(_source(w, page))
    now = graph.get(ref)
    if old.role == "searchbox" and (now is None or not engine.same_identity(old, now)):  # its label is an ad that changes every few seconds ("Rain Coats"): the only one in its place is the same
        there = [[n for n in g.values() if n.role == old.role] for g in (graph, was)]
        if [len(x) for x in there] == [1, 1] and there[0][0].parent == old.parent:
            now, seen_ref = there[0][0], ref
            ref, old = now.ref, now
            graph[seen_ref] = now  # the caller goes on with the ref it was given
    if now is None or not engine.same_identity(old, now):
        raise ChopperError(Code.BROWSER, "ref is stale: the page changed; call find_elements again",
                           ref=ref, expected_role=old.role)
    if action and action not in now.actions and not (action == "click" and "type" in now.actions):  # some fields open their list only on a click
        raise ChopperError(Code.BROWSER, f"element does not support '{action}'", ref=ref, actions=now.actions)
    loc = page.locator(f"aria-ref={ref}")
    if not reading:
        _acting(w, page, loc)
    return loc, engine.fingerprint(graph)


_NEW_TAB_JS = "e => { const l = e.closest('a[href],area[href]'); return !!l && l.target === '_blank'; }"


def _await_new_tab(w: _Window, page, url: str) -> None:
    """A slow site's new tab shows only once the site answers. Through the extension it opens in this tab instead."""
    end = time.monotonic() + browser_settings().new_tab_wait_s
    while time.monotonic() < end and not (w.popups or w.wanted or w.downloads or page.is_closed() or page.url != url):
        page.wait_for_timeout(100)


def _await_file(w: _Window, page) -> None:
    """An empty tab: its file starts, or its address comes, only once the site answers."""
    end = time.monotonic() + browser_settings().new_tab_wait_s
    while time.monotonic() < end and not (w.saving or w.downloads or page.is_closed() or page.url not in ("", "about:blank")):
        _keep_saving(w)
        page.wait_for_timeout(50)


def _files_in(w: _Window, page) -> None:
    """Until the downloads that have started are in the folder, at most nav_timeout_ms."""
    end = time.monotonic() + browser_settings().nav_timeout_ms / 1000
    while w.saving and time.monotonic() < end and not page.is_closed():
        page.wait_for_timeout(50)


def _name_downloads(w: _Window, data: dict[str, Any]) -> None:
    if w.downloads:
        data["downloads"], w.downloads = w.downloads, []
        if empty := [f for f in data["downloads"] if not Path(f).stat().st_size]:
            data["empty_downloads"] = empty  # the agent must not take these for the files


def _seen(page, look: Callable[[], Any]) -> Any:
    """What a look at the page gives. Some shops load themselves again right after they opened: then look at the new page.
    Only for looks, never for an action."""
    for left in (2, 1, 0):
        try:
            return look()
        except Exception as exc:
            if not left or not any(m in str(exc) for m in ("context was destroyed", "Cannot find context")):
                raise
            page.wait_for_load_state("domcontentloaded")


def _after(w: _Window, page, before: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    if not page.is_closed():
        _settle(w, page)
    _follow(w)
    if w.page is not None and w.page is not page and not w.page.is_closed():
        _settle(w, w.page)
        if w.page.url in ("", "about:blank") and not w.page.evaluate("() => !!document.body?.childNodes.length"):
            _await_file(w, w.page)
    if w.page is not None:
        _files_in(w, w.page)
    if w.downloads and w.before and w.page.url in ("", "about:blank"):
        w.page.close()  # the tab was only there for the download
        _follow(w)
    if w.page is not page:
        extra = {**(extra or {}), "new_tab" if page in w.before else "tab_closed": True}
        page = _require_page(w)
    graph, title = _seen(page, lambda: (engine.build(_source(w, page))[0], page.title()))
    w.site = _site(page.url)
    data = {"window": w.name, "url": page.url, "title": title, "changed": engine.fingerprint(graph) != before,
            **(extra or {})}
    _name_downloads(w, data)
    return ok(data, resolved_by=RESOLVED_BY, evidence_level=EVIDENCE_UNPROVEN)


# -- DiscoverySurface ---------------------------------------------------------

class BrowserDiscovery:
    def find_elements(self, target: BrowserTarget, keywords: list[str], page: int) -> dict[str, Any]:
        return _run(target.window, lambda w: ok(engine.find(_source(w, _require_page(w)), keywords, page),
                                                resolved_by="aria_snapshot_bfs"))

    def find_near(self, target: BrowserTarget, ref: str, keywords: list[str] | None, control_type: str | None,
                  limit: int | None) -> dict[str, Any]:
        return _run(target.window, lambda w: ok(engine.near(_source(w, _require_page(w)), ref, keywords, control_type,
                                                            limit, code=Code.BROWSER), resolved_by="aria_snapshot_near"))

    def get_ui_tree(self, target: BrowserTarget, debug: bool, start_ref: str, depth: int,
                    max_nodes: int) -> dict[str, Any]:
        def go(w):
            page = _require_page(w)
            summary = engine.tree_summary(_source(w, page), debug, start_ref, depth, max_nodes, code=Code.BROWSER)
            return ok({"window": w.name, "url": page.url, "title": page.title(), **summary},
                      resolved_by="aria_snapshot_bfs")
        return _run(target.window, go)

    def state_hash(self, window: str | None = None) -> str | None:
        def go(w):
            page = _require_page(w)
            text = f"{page.url}\n{page.aria_snapshot(mode='ai')}"  # the snapshot carries field values and states
            return ok({"hash": hashlib.sha256(text.encode("utf-8")).hexdigest()})
        out = _run(window or "main", go)
        return out["data"]["hash"] if out["ok"] else None


# -- tasks for the user (login, captcha, approvals) --------------------------------

def _block_marker(page) -> str | None:
    if (title := page.title().strip().lower()).startswith(search_settings().block_titles):
        return title
    seen = " ".join((page.url, page.title(), page.evaluate("() => (document.body?.innerText || '').slice(0, 3000)"))).lower()
    return next((m for m in search_settings().block_markers if m in seen), None)


def _raise(w: _Window, state: str) -> dict[str, Any]:
    """Bring the window up for the user ("normal") or put it away again ("minimized")."""
    page = _require_page(w)
    if browser_settings().headless:
        return ok({"window_state": "headless"})
    got = "normal" if w.tab and state != "normal" and _reviewed(but=w) else _set_window(page, state)
    w.user_control = state == "normal"
    w.asking = w.asking and not w.user_control
    if state != "normal":
        _unmark(w)
    if state == "normal":
        page.bring_to_front()
    return ok({"window_state": got})


def user_task(w: _Window, kind: usertasks.Kind, reason: str, detail: dict[str, Any] | None = None,
              approve: Callable[[_Window], dict[str, Any]] | None = None, batch: str | None = None) -> usertasks.UserTask:
    """A task for the user on this window: Show/Done raise and put away the window; approve runs the exact action."""
    name = w.name
    handlers: dict[str, usertasks.Handler] = {
        "show": lambda t: _run(name, lambda w: _raise(w, "normal")),
        "done": lambda t: _run(name, lambda w: _raise(w, "minimized")),
        "reject": lambda t: {"ok": True},
    }
    if approve is not None:
        handlers["approve"] = lambda t: _run(name, approve)
    return usertasks.create(kind, f"browser:{w.key}", reason, handlers, window=name, detail=detail, batch=batch)


def show_window(window: str, state: str) -> dict[str, Any]:
    """Raise ("normal") or put away ("minimized") a window for the user: Show / Done of a task."""
    return _run(window, lambda w: _raise(w, state))


def _needs_approval(w: _Window, reason: str, detail: dict[str, Any], loc=None) -> dict[str, Any]:
    """The guard said no: mcp/guarded.py turns this into a task for the user. look: a picture of what is asked about, for the
    user only; mark: frames it on the page itself once the user has the window up."""
    out = {"reason": reason, "screen": f"browser:{w.key}", "window": w.name, "detail": {"url": w.page.url if w.page else "", **detail}}
    try:
        el = loc.element_handle(timeout=browser_settings().action_timeout_ms)
        out["look"], out["mark"] = _close_up(w.page, el), lambda: _run(w.name, lambda w: _mark(w, el))
    except Exception:
        pass  # best effort: the card then has its text only
    w.asking = True
    return err(Code.APPROVAL, reason, out)


def _close_up(page, el) -> dict[str, Any]:
    """The element with some of the page around it, as a file; box: where it is in that picture (x, y, width, height as fractions)."""
    cfg = browser_settings()
    el.evaluate("e => e.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'})")  # Playwright's own waits for two drawn frames
    box, (width, height) = el.bounding_box(), page.evaluate("() => [innerWidth, innerHeight]")
    x, y = max(box["x"] - cfg.look_margin_px, 0), max(box["y"] - cfg.look_margin_px / 2, 0)
    w, h = min(box["x"] + box["width"] + cfg.look_margin_px, width) - x, min(box["y"] + box["height"] + cfg.look_margin_px / 2, height) - y
    jpg = page.screenshot(type="jpeg", quality=80, clip={"x": x, "y": y, "width": w, "height": h}, timeout=cfg.action_timeout_ms)
    return {"file": usertasks.save_look(jpg), "box": [(box["x"] - x) / w, (box["y"] - y) / h, box["width"] / w, box["height"] / h]}


def _mark(w: _Window, el) -> dict[str, Any]:
    """Chrome's own mark, as in its developer tools: the page is not changed and cannot notice."""
    _unmark(w)
    el.scroll_into_view_if_needed(timeout=browser_settings().action_timeout_ms)
    b = el.bounding_box()
    cdp = w.marking = w.context.new_cdp_session(w.page)
    cdp.send("DOM.enable")
    cdp.send("Overlay.enable")
    node = cdp.send("Runtime.evaluate", {"expression": f"document.elementFromPoint({b['x'] + b['width'] / 2}, {b['y'] + b['height'] / 2})"})
    orange = {"r": 255, "g": 122, "b": 0}
    cdp.send("Overlay.highlightNode", {"objectId": node["result"]["objectId"], "highlightConfig": {
        "showInfo": False, "contentColor": {**orange, "a": .2}, "paddingColor": {**orange, "a": .2}, "borderColor": {**orange, "a": .9}}})
    return ok({"marked": True})


def _unmark(w: _Window) -> None:
    cdp, w.marking = w.marking, None
    if cdp is not None:
        try:
            cdp.detach()
        except Exception:
            pass  # its page is gone, and the mark with it


_FIELD_ROLES = {"textbox", "searchbox", "combobox", "checkbox", "radio", "switch", "spinbutton", "slider", "option"}
_NOISE = re.compile(r"\s*\[(?:ref=[^\]]*|active|cursor=[^\]]*)\]")


def field_lines(snapshot: str) -> list[str]:
    """The snapshot lines of form fields with their values and states; text, links, ads and focus are left out."""
    lines = (_NOISE.sub("", line).strip().lstrip("- ") for line in snapshot.splitlines())
    return [line for line in lines if re.split(r"[\s:]", line, 1)[0] in _FIELD_ROLES]


def fields_hash(window: str) -> str | None:
    """An approval's view of the page (B22): its address and every field's value and state."""
    def go(w):
        page = _require_page(w)
        text = "\n".join([page.url, *field_lines(page.aria_snapshot(mode="ai"))])
        return ok({"hash": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    out = _run(window, go)
    return out["data"]["hash"] if out["ok"] else None


def _approved(w: _Window) -> None:
    w.allow_post_until = time.monotonic() + guard_settings().allow_s


def request_user(reason: str, window: str = "main", kind: str = "login") -> dict[str, Any]:
    if not reason.strip():
        return err(Code.POLICY, "reason must say what the user should do, e.g. 'log in to chatgpt.com'")
    if kind not in ("login", "captcha", "review"):
        return err(Code.POLICY, "kind must be login, captcha or review")

    def go(w):
        page = _require_page(w)
        task = user_task(w, kind, reason.strip(), {"url": page.url})
        return ok({"waiting_for_user": True, "task_id": task.id, "window": w.name, "url": page.url},
                  resolved_by="user_task", evidence_level=EVIDENCE_UNPROVEN)
    return _run(window, go)


# -- pictures of the page (B26) ---------------------------------------------------

def _ask_picture(w: _Window, job: _Pictures, site: str, reason: str,
                 audit: Callable[[str, dict[str, Any]], None]) -> usertasks.UserTask:
    def answer(kind: str, apply: Callable[[], None]) -> usertasks.Handler:
        def handler(_task) -> dict[str, Any]:
            apply()
            audit(kind, {"site": site, "window": w.name})
            return {"ok": True}
        return handler

    return usertasks.create(
        "picture", f"browser:{w.key}", f"let the agent see pictures of {site}: {reason}", {
            "approve": answer("pictures_allowed_job", lambda: job.allowed.add(site)),
            "always": answer("pictures_allowed_always", lambda: pictures.allow(site)),
            "reject": answer("pictures_refused", lambda: job.refused.add(site)),
        }, window=w.name, detail={"site": site})


def _secret_fields(page) -> list:
    """Password fields, and any field holding a vault value: painted over in a picture."""
    values = [v for v, _ in get_redactor().vault.saved_values() if v]
    out = []
    for frame in page.frames:
        try:
            fields = frame.locator("input, textarea, [contenteditable]")
            texts = fields.evaluate_all("els => els.map(e => e.type === 'password' ? null : e.isContentEditable ? "
                                        "e.innerText : String(e.value ?? ''))")
        except Exception as exc:
            if frame.is_detached():
                continue
            raise ChopperError(Code.BROWSER, "could not check the page for passwords, so no picture was taken; "
                                             "try again") from exc
        out += [fields.nth(i) for i, t in enumerate(texts) if t is None or any(v.casefold() in t.casefold() for v in values)]
    return out


def picture(reason: str, window: str, audit: Callable[[str, dict[str, Any]], None]) -> tuple[dict[str, Any], bytes | None]:
    """What the window shows, as a JPEG kept in memory only, on a site the user allowed; else a task asks them."""
    shot: list[bytes] = []

    def go(w):
        page = _require_page(w)
        site = pictures.site(page.url)
        if site is None:
            return err(Code.POLICY, "pictures are only for http/https pages")
        job = _PICTURES
        if site in job.refused:
            return err(Code.POLICY, f"the user does not allow pictures of {site}; work without them", {"site": site})
        if site not in job.allowed and site not in pictures.always():
            with job.lock:  # several windows asking at once: one question
                task = usertasks.get(job.tasks.get(site, ""))
                if task is None or task.state in usertasks.FINAL:
                    if not reason.strip():
                        return err(Code.POLICY, "reason must tell the user why you need to see the page")
                    task = _ask_picture(w, job, site, reason.strip(), audit)
                    job.tasks[site] = task.id
            return err(Code.APPROVAL, f"waiting for the user to allow pictures of {site} in the Chopper app",
                       {"task_id": task.id, "site": site, "window": w.name,
                        "next": usertasks.NEXT + ". If approved, call browser_screenshot again"})
        cfg = browser_settings()
        image = page.screenshot(type="jpeg", quality=cfg.picture_quality, scale="css", mask=_secret_fields(page),
                                mask_color="#000000")
        if pictures.site(page.url) != site:
            return err(Code.BROWSER, "the page moved to another site meanwhile; no picture was sent")
        audit("page_picture", {"site": site, "window": w.name})
        shot.append(image)
        width, height = page.evaluate("[innerWidth, innerHeight]")
        return ok({"window": w.name, "url": page.url, "title": page.title(), "width": width, "height": height},
                  resolved_by="page_picture", evidence_level=EVIDENCE_UNPROVEN)
    out = _run(window, go)
    return out, shot[0] if out["ok"] else None


# -- actions --------------------------------------------------------------------

def _site(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")


def _reuse(name: str, url: str, reason: str) -> str:
    """One window per site (user decision 2026-12-27): the window to open url in. A new name on a site the agent already has
    open means that window, unless it gives a reason, the page there holds unsent input or it waits for the user."""
    if not browser_settings().one_window_per_site or not WINDOW_RE.match(name or "") or name in _WINDOWS or bridge.status():
        return name  # through the extension, windows are tabs in the user's own Chrome
    waiting = {t.screen for t in usertasks.all_tasks() if t.state not in usertasks.FINAL}
    with _WLOCK:  # several calls can arrive together
        if name in _WINDOWS:
            return name
        for w in _WINDOWS.values() if not reason.strip() else ():
            if w.site == _site(url) and not (w.apart or w.filled or f"browser:{w.key}" in waiting):
                return w.name
        w = _WINDOWS[name] = _Window(name)
        w.site, w.apart = _site(url), bool(reason.strip())
        if any(x is not w and x.site == w.site and x.open for x in _WINDOWS.values()):
            w.tab = True  # a second page on a site that is open: a tab, no window of its own
    return name


def navigate(url: str, window: str = "main", second_window_reason: str = "") -> dict[str, Any]:
    scheme = urlparse(url).scheme.lower()
    if scheme not in browser_settings().allowed_schemes:
        return err(Code.POLICY, "url scheme not allowed", {"scheme": scheme,
                                                          "allowed": list(browser_settings().allowed_schemes)})
    asked, window = window, _reuse(window, url, second_window_reason)

    def go(w):
        _first_tab(w)
        w.filled = w.asking = False
        page = _page(w)
        _keep_saving(w)
        try:
            try:
                page.goto(url, wait_until="commit")
            except Exception as exc:  # the page before went somewhere by itself at that moment and cut this off
                if not any(m in str(exc) for m in ("ERR_ABORTED", "interrupted by another navigation")) or "Download is starting" in str(exc):
                    raise
                page.wait_for_timeout(browser_settings().settle_ms)
                if not w.downloads:
                    page.goto(url, wait_until="commit")
        except Exception as exc:
            if "ERR_BLOCKED_BY_CLIENT" in str(exc) and scheme == "http":
                return err(Code.BROWSER, "Chrome asks before it opens a page without encryption (http). Try the https address; if there is none, "
                           "call request_user_browser: the user can choose 'Continue to site' there. Then open the address again.",
                           {"user_needed": "unencrypted page"})
            if "Download is starting" not in str(exc):
                raise
            end = time.monotonic() + browser_settings().nav_timeout_ms / 1000
            while not w.downloads and time.monotonic() < end:  # the address was a file: the page before it stays
                page.wait_for_timeout(50)

        def look():
            whole = _loaded(w, page)
            _settle(w, page, waited=True)
            end = time.monotonic() + browser_settings().empty_page_ms / 1000
            while page.evaluate(_EMPTY_JS) and time.monotonic() < end:  # it may fill itself, or load itself again
                page.wait_for_timeout(100)
            return whole, engine.build(_source(w, page))[0], page.title(), _block_marker(page)
        whole, graph, title, marker = _seen(page, look)
        data = {"window": w.name, "url": page.url, "title": title, "node_count": len(graph)}
        data["browser"] = "extension" if w.extension else "chopper"
        _name_downloads(w, data)
        w.site = _site(page.url)
        if not whole:
            data["still_loading"] = "the page's text is there; some pictures or ads were still loading"
        if not marker and page.evaluate(_EMPTY_JS):
            data["empty"] = ("the page opened but shows nothing; often a robot check that did not let this browser through. Look again after a few "
                             "seconds; if it stays empty, ask the user with request_user_browser or use another site")
        if asked != w.name:
            data["note"] = (f"This site is already open in window '{w.name}', so the page was opened there, in place of the one "
                            f"before, and window '{asked}' was not opened. Go on with window='{w.name}'. If you need both pages "
                            "at the same time, call browser_navigate again with second_window_reason.")
        if marker:
            data["user_needed"] = marker  # a bot check: ask the user with request_user_browser
        return ok(data, resolved_by="playwright_goto", evidence_level=EVIDENCE_UNPROVEN)
    out = _run(window, go, create=True)
    if ((out.get("error") or {}).get("details") or {}).get("opening"):  # about 1 new window in 100 is gone while it opens; nothing happened in it yet
        close(window, handover=False)
        out = _run(window, go, create=True)
    return out


_EMPTY_JS = """() => !document.body || document.body.tagName === 'BODY' && !document.body.innerText.trim()
  && !document.querySelector('img,svg,canvas,video,iframe,object,embed,input,textarea,select,button')"""


# Certain that a click lands on this element: in one piece, enabled, not moving, nothing over it.
_READY_JS = """async el => {
  if (window !== window.top || el.disabled || el.closest('[aria-disabled="true"], [inert], fieldset:disabled')) return false;
  const box = () => { const r = el.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].join(); };
  let r = el.getBoundingClientRect();
  if (r.top < 0 || r.left < 0 || r.bottom > innerHeight || r.right > innerWidth)
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
  const was = box();
  await new Promise(done => setTimeout(done, 30));
  if (box() !== was || el.getClientRects().length !== 1) return false;
  for (let e = el; e; e = e.parentElement)
    if (e.getAnimations().some(a => a.playState === 'running')) return false;
  r = el.getBoundingClientRect();
  const hit = el.getRootNode().elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility === 'visible' && !!hit && el.contains(hit);
}"""


def _ready(loc) -> bool:
    """Playwright checks this over two drawn frames, and a minimized window draws one a second: 2 s for every click.
    When this quicker look is not certain, Playwright's own check decides."""
    try:
        return bool(loc.evaluate(_READY_JS))
    except Exception:
        return False


def click(ref: str, window: str = "main", guarded: bool = True) -> dict[str, Any]:
    def go(w):
        page = _require_page(w)
        loc, before = _checked_locator(w, page, ref, "click")
        if guarded:
            node, info = engine.known(w.graph_key, ref), loc.evaluate(guard.ELEMENT_INFO_JS)
            link = node  # words inside a link press the link: judged by its name and by their own
            while link and link.role != "link":
                link = engine.known(w.graph_key, link.parent) if link.parent else None
            words = node.name or " ".join(loc.evaluate("e => e.innerText || e.textContent || ''").split())[:200]  # the snapshot leaves out a name its heading already has
            if reason := guard.browser_click_reason("link" if link else node.role, words, info) or link and guard.browser_click_reason("link", link.name or link.words, info):
                return _needs_approval(w, reason, {"action": "click", "element": f'{node.role} "{words}"'}, loc)
        else:
            _approved(w)
        opens, url = loc.evaluate(_NEW_TAB_JS), page.url
        loc.click(force=_ready(loc))
        if opens:
            _await_new_tab(w, page, url)
        return _after(w, page, before)
    return _run(window, go)


_VALUE_JS = "el => el.isContentEditable ? el.innerText : el.value"
# a field where the last letter can be a real key press; a date or number field takes only a whole value
_KEYED_JS = "el => el.tagName === 'INPUT' && ['', 'text', 'search', 'tel', 'email', 'url'].includes(el.getAttribute('type') || '')"


def _fill(loc, text: str) -> str:
    """Type like a person at the end: some pages look for suggestions only after a key press."""
    if len(text) > 1 and text[-1].isprintable() and loc.evaluate(_KEYED_JS):
        loc.fill(text[:-1])
        loc.press_sequentially(text[-1])
        if (now := loc.evaluate(_VALUE_JS) or "") and " ".join(text.split()) in " ".join(now.split()):
            return now
    loc.fill(text)
    if text and not loc.evaluate(_VALUE_JS):  # a page can empty a field that something covers: bring it into the clear
        loc.evaluate("e => e.scrollIntoView({block: 'center', behavior: 'instant'})")
        loc.fill(text)
    return loc.evaluate(_VALUE_JS) or ""


def _emptied(w: _Window, ref: str, out: dict[str, Any]) -> dict[str, Any]:
    """After another field was filled: did the page take back the text typed before? Pages do when it was not one of theirs."""
    if not out.get("ok") or not w.typed or w.typed[0] == ref or w.page.url != w.typed[1]:
        return out
    was, _, name = w.typed
    try:
        if engine.known(w.graph_key, was) and not (w.page.locator(f"aria-ref={was}").evaluate(_VALUE_JS, timeout=1000) or "").strip():
            out["data"]["emptied"] = {"ref": was, "field": name, "next": "the page emptied this field after you left it; it probably takes only its own "
                                      "suggestions: browser_type it again, find_elements the text a second later and click the suggestion"}
    except Exception:
        pass  # the field is gone: nothing to say about it
    return out


def type_text(ref: str, text: str, submit: bool, window: str = "main", guarded: bool = True) -> dict[str, Any]:
    def go(w):
        page = _require_page(w)
        loc, before = _checked_locator(w, page, ref, "type")
        if loc.evaluate("e => !!e.readOnly"):
            return err(Code.BROWSER, "this field is read-only: browser_click it (many pages then open the real one), then find_elements again", {"ref": ref})
        current = _fill(loc, text)  # rich editors (contenteditable: ChatGPT, Gemini) have no value and rewrite spaces
        w.filled = True
        verified = " ".join(text.split()) in " ".join(current.split())  # compared in-process; never echoed
        if not verified:  # a page that is still starting puts its own empty field over what was typed
            page.wait_for_timeout(browser_settings().settle_ms)
            verified = " ".join(text.split()) in " ".join(_fill(loc, text).split())
        if not verified:
            return err(Code.BROWSER, "typed text did not read back from the element", {"ref": ref},
                       resolved_by=RESOLVED_BY, evidence_level=EVIDENCE_UNPROVEN)
        if submit and guarded:
            node = engine.known(w.graph_key, ref)
            if reason := guard.browser_enter_reason(node.role, node.name, loc.evaluate(guard.ELEMENT_INFO_JS)):
                # the text stays typed, so the user can review it; approving types it again and presses Enter
                return _needs_approval(w, reason, {"action": "type and press Enter", "element": f'{node.role} "{node.name}"'}, loc)
        if submit:
            _approved(w) if not guarded else None
            loc.press("Enter")
            w.filled = False
        name = engine.known(w.graph_key, ref).name
        out = _emptied(w, ref, _after(w, page, before, {"value_verified": True, "submitted": submit}))
        w.typed = None if submit or not text.strip() else (ref, page.url, name)
        return out
    return _run(window, go)


def read_text(ref: str, offset: int, max_chars: int | None, window: str = "main") -> dict[str, Any]:
    limit = browser_settings().read_max_chars
    cap = min(max_chars or limit, limit)
    if offset < 0 or cap < 1:
        return err(Code.POLICY, "offset must be >= 0 and max_chars >= 1", {"offset": offset, "max_chars": max_chars})

    def go(w):
        page = _require_page(w)
        if "." in ref:  # a loose line of text: Playwright cannot locate it, but the snapshot holds its words
            old, now = engine.known(w.graph_key, ref), engine.build(_source(w, page))[0].get(ref)
            if old is None or now is None or not engine.same_identity(old, now):
                raise ChopperError(Code.BROWSER, "ref is stale: the page changed; call find_elements again", ref=ref)
            return ok(redacted_page(now.name, offset, cap), resolved_by=RESOLVED_BY, evidence_level=EVIDENCE_UNPROVEN)
        loc, _ = _checked_locator(w, page, ref, None, reading=True)
        return ok(redacted_page(loc.inner_text(), offset, cap), resolved_by=RESOLVED_BY, evidence_level=EVIDENCE_UNPROVEN)
    return _run(window, go)


def redacted_page(text: str, offset: int = 0, cap: int | None = None) -> dict[str, Any]:
    text = get_redactor().redact(text) or ""  # the whole text first: a page edge must not split a name
    end = offset + (cap or browser_settings().read_max_chars)
    cut = next((m for m in _PH_RE.finditer(text) if m.start() < end < m.end()), None)
    if cut:  # never cut a placeholder; the page runs a few chars long instead
        end = cut.end()
    more = end < len(text)
    return {"text": text[offset:end], "chars": len(text), "offset": offset, "next_offset": end if more else None,
            "truncated": more}


# The page notes when each part of it last changed, from the first look on: a text that already stood still for quiet_s is not waited for again.
_NOTE_JS = """const still = window.__chopperStill ??= (() => {
    const s = {from: performance.now(), inside: new WeakMap(), whole: new WeakMap()};
    new MutationObserver(all => {
      const now = performance.now(), up = new Set();
      for (const r of all) {
        if (r.type === 'attributes') s.whole.set(r.target, now);
        r.addedNodes.forEach(n => s.whole.set(n, now));
        for (let e = r.target; e && !up.has(e); e = e.parentNode) { up.add(e); s.inside.set(e, now); }
      }
    }).observe(document, {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class', 'style', 'hidden']});
    s.ms = e => {
      let at = Math.max(s.from, s.inside.get(e) || 0);
      for (let a = e; a; a = a.parentNode) at = Math.max(at, s.whole.get(a) || 0);
      return performance.now() - at;
    };
    return s;
  })();"""

_FIND_JS = """w => {
  """ + _NOTE_JS + """
  const all = [...document.querySelectorAll(w.css)], e = w.last ? all[all.length - 1] : all[w.nth];
  if (!e) return {n: all.length, text: ''};
  if (e.type === 'password') return {n: all.length, text: '', secret: true};
  const field = ['INPUT', 'TEXTAREA'].includes(e.tagName);  // what is typed changes without the page saying so
  return {n: all.length, text: (field ? e.value : e.innerText) || '', still: field ? 0 : still.ms(e)};
}"""


def _look(w: _Window, where: dict[str, Any]) -> tuple[str, str, float]:
    """(text, mark, seconds unchanged and without an action of Chopper's) of the element at where; the mark changes when the
    text or the number of such elements does."""
    out = _require_page(w).evaluate(_FIND_JS, where)
    if out.get("secret"):
        raise ChopperError(Code.POLICY, "a password field cannot be copied")
    return out["text"].strip(), hashlib.sha256(f"{out['n']}|{out['text']}".encode()).hexdigest()[:16], \
        min(out.get("still", 0) / 1000, time.monotonic() - w.acted)


def page_state(window: str, where: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Internal, for replay: the open window's address, and the mark of the text a later step will copy."""
    if not is_open(window):
        return None
    out = _run(window, lambda w: ok({"url": _require_page(w).url, "mark": _look(w, where)[1] if where else None}))
    return out["data"] if out["ok"] else None


def copy_text(name: str, ref: str = "", where: dict[str, Any] | None = None, changed_from: str = "",
              wider: int = 0, window: str = "main") -> dict[str, Any]:
    """Wait until the element's text is there and has stopped changing (a streamed answer), then keep the whole text as
    {{copied:<name>}}. where (from an earlier copy) finds the same place again with other text in it.
    shortcut: the main frame only; text inside an iframe or a closed shadow root cannot be copied."""
    if not clips.NAME_RE.fullmatch(name):
        return err(Code.POLICY, "name must be like 'answer': lowercase letters, digits, '_'")
    if bool(ref) == bool(where):
        return err(Code.POLICY, "give either ref or where")
    cfg = browser_settings()
    if ref:
        out = _run(window, lambda w: ok(_checked_locator(w, _require_page(w), ref, None, reading=True)[0].evaluate(
            f"(e, n) => {{ while (n-- && e.parentElement && e.parentElement !== document.body) e = e.parentElement; "
            f"return ({_WHERE_JS})(e); }}", wider)))
        if not out["ok"]:
            return out
        where = out["data"]
    start = since = time.monotonic()
    last, before, ticks = None, None, 0
    while True:
        out = _run(window, lambda w: ok(dict(zip(("text", "mark", "still"), _look(w, where)))))
        now = time.monotonic()
        if out["ok"]:
            text, mark = out["data"]["text"], out["data"]["mark"]
            if mark != last:
                tick = before is not None and _DIGIT.sub("0", before) == _DIGIT.sub("0", text)
                ticks += tick
                if not tick or ticks <= cfg.counter_ticks:  # as in wait: a counter that runs on is not waited for
                    since = now
                last, before = mark, text
            if text and mark != changed_from and max(now - since, out["data"]["still"]) >= cfg.quiet_s:
                clips.put(name, text)
                return ok({"window": window, "name": name, "where": where, "mark": mark, **redacted_page(text)},
                          resolved_by="page_text", evidence_level=EVIDENCE_UNPROVEN)
        elif not is_open(window) or out["error"]["code"] == Code.POLICY:
            return out
        if now - since >= cfg.copy_idle_s or now - start >= cfg.wait_max_s:
            return err(Code.TIMEOUT, "the page could not be read" if not last else "the text there kept changing"
                       if now - since < cfg.copy_idle_s else "no new text showed up where it was copied before", {"window": window, "waited_s": round(now - start)})
        time.sleep(cfg.wait_poll_s)


_EXTRACT = """([s, n]) => {
  const out = [];
  for (const it of document.querySelectorAll(s.item)) {
    const a = it.querySelector(s.link);
    if (!a || !a.href) continue;
    const t = (s.title && it.querySelector(s.title)) || a, sn = s.snippet && it.querySelector(s.snippet);
    const title = t.innerText.trim();
    if (title) out.push({title, url: a.href, snippet: sn ? sn.innerText.trim() : ""});
    if (out.length >= n) break;
  }
  return out;
}"""


def _unwrap(url: str) -> str:
    """Result links that go through the engine's redirect -> the target url."""
    q = parse_qs(urlparse(url).query)
    if "uddg" in q:  # duckduckgo
        return q["uddg"][0]
    if "/url" in url and "q" in q:  # google
        return q["q"][0]
    if "bing.com/ck/" in url and q.get("u", [""])[0].startswith("a1"):
        b64 = q["u"][0][2:]
        try:
            return base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-8")
        except ValueError:
            pass
    return url


def _search_one(name: str, query: str, n: int, window: str) -> dict[str, Any]:
    eng = search_settings().engines[name]

    def go(w):
        _first_tab(w)
        page = _page(w)
        try:
            page.goto(eng["url"].format(q=quote_plus(query)), wait_until=browser_settings().wait_until)
            page.wait_for_selector(eng["item"], timeout=search_settings().result_wait_ms)
        except Exception:
            pass  # no result list in time (a bot check, an error page): judged below
        _settle(w, page)
        try:
            found = page.evaluate(_EXTRACT, [eng, n])
        except Exception:  # a late redirect (Bing's rdr=1) replaced the page mid-read: read the new one
            _settle(w, page)
            found = page.evaluate(_EXTRACT, [eng, n])
        if found:
            results = [{**r, "url": _unwrap(r["url"])} for r in found]
            return ok({"engine": name, "results": results, "url": page.url})
        blocked = _block_marker(page)
        return ok({"engine": name, "results": [], "reason": f"bot check ({blocked})" if blocked else "no results"})
    return _run(window, go, create=True)


def search(query: str, max_results: int | None = None, window: str = "main") -> dict[str, Any]:
    """Try each engine in order; the first with results wins. A blocked engine is skipped, never worked around."""
    cfg = search_settings()
    if not query.strip():
        return err(Code.POLICY, "query must not be empty")
    n = max(1, min(max_results or cfg.max_results, cfg.max_results))
    tried = []
    with Timer() as t:
        for name in cfg.order:
            if name not in cfg.engines:
                return err(Code.POLICY, f"unknown search engine '{name}'", {"engines": list(cfg.engines)})
            out = _search_one(name, query, n, window)
            if not out["ok"]:
                tried.append({"engine": name, "reason": out["error"]["message"]})
                continue
            if out["data"]["results"]:
                return stamp(ok({"engine": name, "query": query, "window": window, "results": out["data"]["results"],
                                 "skipped": tried, "page_url": out["data"]["url"]}, resolved_by="search_page",
                                evidence_level=EVIDENCE_UNPROVEN), duration_ms=t.elapsed_ms(), run_id=out.get("run_id"))
            tried.append({"engine": name, "reason": out["data"]["reason"]})
    return stamp(err(Code.BROWSER, "every search engine was blocked or returned nothing", {"skipped": tried}),
                 duration_ms=t.elapsed_ms())


def wikipedia(query: str, max_chars: int | None = None) -> dict[str, Any]:
    """Wikipedia's free public API (no key): top matching pages and the plain-text summary of the best one."""
    cfg, limit = search_settings(), browser_settings().read_max_chars
    if not query.strip():
        return err(Code.POLICY, "query must not be empty")
    base = f"https://{cfg.wikipedia_lang}.wikipedia.org"

    def get(url: str) -> Any:
        req = urllib.request.Request(url, headers={"User-Agent": cfg.user_agent, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=cfg.wikipedia_timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    with Timer() as t:
        try:
            pages = get(f"{base}/w/rest.php/v1/search/page?q={quote_plus(query)}&limit=5")["pages"]
            if not pages:
                return stamp(err(Code.NOT_FOUND, "no Wikipedia page matches", {"query": query}), duration_ms=t.elapsed_ms())
            top = get(f"{base}/api/rest_v1/page/summary/{quote(pages[0]['key'], safe='')}")
        except Exception as exc:
            return stamp(err(Code.BROWSER, f"Wikipedia request failed: {type(exc).__name__}: {exc}"),
                         duration_ms=t.elapsed_ms())
        extract = top.get("extract") or ""
        cap = min(max_chars or limit, limit)
        data = {"title": top.get("title"), "description": top.get("description"), "summary": extract[:cap],
                "truncated": len(extract) > cap, "url": top.get("content_urls", {}).get("desktop", {}).get("page"),
                "other_matches": [{"title": p["title"], "description": p.get("description")} for p in pages[1:]]}
    return stamp(ok(data, resolved_by="wikipedia_api", evidence_level=EVIDENCE_UNPROVEN), duration_ms=t.elapsed_ms())


_PIECE = 600_000  # bytes; about 800 KB as text, under Chrome's 1 MB per message
_FOCUSED_JS = ("() => { const e = document.activeElement; if (!e || e === document.body) return null; "
               "return {...(" + guard.ELEMENT_INFO_JS + ")(e), role: e.getAttribute('role') || e.tagName.toLowerCase(), "
               "name: e.getAttribute('aria-label') || e.getAttribute('name') || e.id || ''}; }")


def _give_file(w: _Window, box, path: Path) -> int | None:
    """Put the file into the file input; how many bytes the page saw arrive."""
    from playwright.sync_api import Error
    seen = box.evaluate_handle("e => { const g = {}; e.addEventListener('change', () => { g.size = e.files[0]?.size; }, "
                               "{once: true, capture: true}); return g; }")
    if w.extension:  # Chrome takes at most 1 MB per message from the bridge, and lets an extension name a path only with an extra permission
        parts = box.evaluate_handle("() => []")
        with path.open("rb") as f:
            while piece := f.read(_PIECE):
                parts.evaluate("(a, s) => { a.push(Uint8Array.from(atob(s), c => c.charCodeAt(0))); }", base64.b64encode(piece).decode())
        box.evaluate("""(e, [parts, name, type, lastModified]) => {
            const d = new DataTransfer(); d.items.add(new File(parts, name, {type, lastModified})); e.files = d.files;
            for (const t of ['input', 'change']) e.dispatchEvent(new Event(t, {bubbles: true, composed: true})); }""",
                     [parts, path.name, mimetypes.guess_type(path.name)[0] or "", int(path.stat().st_mtime * 1000)])
    else:
        box.set_input_files(str(path))
    try:
        return seen.evaluate("g => g.size")
    except Error:  # the page went on to another page with the file
        return path.stat().st_size


def upload(ref: str, file: str, window: str = "main") -> dict[str, Any]:
    """Attach a file from an upload folder: a file input directly, or the button that opens the file chooser."""
    from .documents import upload_path
    try:
        path = upload_path(file)
    except ChopperError as exc:
        return err(exc.code, exc.message, exc.details)

    def go(w):
        page = _require_page(w)
        loc, before = _checked_locator(w, page, ref, None)
        if loc.evaluate("e => e.tagName === 'INPUT' && e.type === 'file'"):
            box = loc.element_handle()
        else:
            with page.expect_file_chooser(timeout=browser_settings().action_timeout_ms) as chooser:
                loc.click(force=_ready(loc))
            box = chooser.value.element
        got = _give_file(w, box, path)
        if got != path.stat().st_size:
            return err(Code.BROWSER, f"the page did not get the whole file ({got or 0} of {path.stat().st_size} bytes); nothing was uploaded")
        w.filled = True
        return _after(w, page, before, {"uploaded": path.name})
    return _run(window, go)


def press_key(key: str, window: str = "main", guarded: bool = True) -> dict[str, Any]:
    if not key or not key.strip():
        return err(Code.POLICY, "key must be a non-empty Playwright key name, e.g. 'Enter' or 'Control+A'")

    def go(w):
        page = _require_page(w)
        _acting(w, page)
        before = engine.fingerprint(engine.build(_source(w, page))[0])
        if guarded and key.rsplit("+", 1)[-1] in ("Enter", "NumpadEnter"):
            info = page.evaluate(_FOCUSED_JS)
            if info and info["tag"] in ("input", "textarea", "select") or (info and info.get("in_form")):
                if reason := guard.browser_enter_reason(info["role"], info["name"], info):
                    return _needs_approval(w, reason, {"action": f"press {key}", "element": f'{info["role"]} "{info["name"]}"'}, page.locator("*:focus"))
        if not guarded:
            _approved(w)
        page.keyboard.press(key)
        return _after(w, page, before)
    return _run(window, go)


def is_open(name: str) -> bool:
    w = _WINDOWS.get(name)
    return w is not None and w.open


_DIGIT = re.compile(r"\d")
_TEXT_JS = "() => { " + _NOTE_JS + " return (document.body ? document.body.innerText : '').replace(/\\s+/g, ' '); }"


def wait(window: str = "main", text: str = "", gone: bool = False, timeout_s: float | None = None) -> dict[str, Any]:
    """Until the page shows text (gone: no longer shows it); without text, until the page's text stops changing (a
    streamed answer). Short looks on the window's thread, so its live view goes on and navigations do no harm.
    A counter that runs on (an ad's "ends in 07:43:29") is not waited for.
    shortcut: the main frame's text only."""
    cfg = browser_settings()
    want, limit = " ".join(text.split()).casefold(), min(timeout_s or cfg.wait_timeout_s, cfg.wait_max_s)
    if gone and not want:
        return err(Code.POLICY, "gone needs text")
    start = time.monotonic()
    last, since, moved, trouble, ticks = None, start, "", None, 0
    while True:
        out = _run(window, lambda w: ok({"text": _require_page(w).evaluate(_TEXT_JS)}))
        now = time.monotonic()
        if out["ok"]:
            seen = out["data"]["text"]
            if seen != last:
                tick = last is not None and _DIGIT.sub("0", last) == _DIGIT.sub("0", seen)
                if last is not None:
                    at = len(os.path.commonprefix((last, seen)))
                    moved = seen[max(0, at - cfg.moved_chars // 2):at + cfg.moved_chars // 2]
                ticks += tick
                if not tick or ticks <= cfg.counter_ticks:
                    since = now
                last = seen
            if ((want in seen.casefold()) != gone) if want else (seen.strip() and now - since >= cfg.quiet_s):
                return ok({"window": window, "waited_s": round(now - start, 1), "chars": len(seen)},
                          resolved_by="page_text", evidence_level=EVIDENCE_UNPROVEN)
        elif not is_open(window):
            return out
        else:
            trouble = (out["error"] or {}).get("message")
        if now - start >= limit:
            why = {"last_change": moved, "still_for_s": round(now - since, 1), "chars": len(last or ""), "trouble": trouble}
            return err(Code.TIMEOUT, "the page did not get there in time", {"window": window, "timeout_s": limit, **why})
        time.sleep(cfg.wait_poll_s)


_SELECTED_JS = "e => e.tagName === 'SELECT' ? [...e.selectedOptions].map(o => [o.label.trim(), o.value]) : null"


# what a nameless field is about, for the user's card: the nearest words around it, without its own options
_AROUND_JS = r"""e => { for (let b = e.parentElement; b && b !== document.body; b = b.parentElement) {
  const c = b.cloneNode(true); c.querySelectorAll('select,script,style').forEach(x => x.remove());
  const t = c.textContent.replace(/\s+/g, ' ').trim(); if (t) return t.length > 200 ? t.slice(0, 199) + '…' : t; } return 'a list without a name'; }"""


def select_option(ref: str, value: str, window: str = "main", guarded: bool = True) -> dict[str, Any]:
    """Pick an option of a native <select> by its visible label (or its value), read back."""
    def go(w):
        page = _require_page(w)
        loc, before = _checked_locator(w, page, ref, None)
        if loc.evaluate(_SELECTED_JS) is None:
            return err(Code.BROWSER, "not a native dropdown: browser_click it, then find_elements and click the option",
                       {"ref": ref})
        want = " ".join(value.split()).casefold()
        labels = loc.evaluate("e => [...e.options].map(o => [o.label.trim(), o.value])")
        hit = next((o for o in labels if " ".join(o[0].split()).casefold() == want), None) or \
            next((o for o in labels if o[1] == value), None)
        if hit is None:  # option texts may be personal: the count only, never the list
            return err(Code.BROWSER, "no option with that label or value", {"ref": ref, "options": len(labels)})
        node = engine.known(w.graph_key, ref)
        if guarded and (reason := guard.browser_select_reason(node.name or loc.evaluate(_AROUND_JS), hit[0])):
            return _needs_approval(w, reason, {"action": "choose", "element": f'{node.role} "{node.name}"', "option": hit[0]}, loc)
        loc.select_option(value=hit[1])
        if hit[1] not in [v for _, v in loc.evaluate(_SELECTED_JS)]:
            return err(Code.BROWSER, "the selected option did not read back", {"ref": ref})
        w.filled = True
        return _emptied(w, ref, _after(w, page, before, {"value_verified": True}))
    return _run(window, go)


def check(ref: str, checked: bool, window: str = "main", guarded: bool = True) -> dict[str, Any]:
    """Set a checkbox, radio or switch to checked/unchecked, read back. Already in that state: nothing is clicked."""
    def go(w):
        page = _require_page(w)
        loc, before = _checked_locator(w, page, ref, "click")
        node = engine.known(w.graph_key, ref)
        if node.role not in ("checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"):
            return err(Code.BROWSER, f"{node.role} is not a checkbox, radio or switch; use browser_click", {"ref": ref})
        if loc.is_checked() == checked:
            return _after(w, page, before, {"value_verified": True, "unchanged": True})
        if guarded and checked:  # "I agree to the terms": same rule as clicking it
            if reason := guard.browser_click_reason(node.role, node.name, loc.evaluate(guard.ELEMENT_INFO_JS)):
                return _needs_approval(w, reason, {"action": "check", "element": f'{node.role} "{node.name}"'}, loc)
        elif not guarded:
            _approved(w)
        loc.set_checked(checked, force=_ready(loc))
        w.filled = True
        if loc.is_checked() != checked:
            return err(Code.BROWSER, "the element did not read back as " + ("checked" if checked else "unchecked"),
                       {"ref": ref})
        return _emptied(w, ref, _after(w, page, before, {"value_verified": True}))
    return _run(window, go)


def windows() -> dict[str, Any]:
    out = []
    for name in sorted(_WINDOWS):
        r = _run(name, lambda w: ok({"window": w.name, "url": w.page.url if w.page and not w.page.is_closed() else None,
                                     "title": w.page.title() if w.page and not w.page.is_closed() else None}))
        if r["ok"]:
            out.append(r["data"])
    return ok({"windows": out})


def _can_hand_over(w: _Window) -> bool:
    cfg = browser_settings()
    return (screens_settings().handover and cfg.persistent and not cfg.headless and not w.adopt_tid
            and w.open)


# something typed that is still on the page: a form filled in and not sent. What was looked for stays in a shop's search box: no form.
_LEFT_JS = "() => { const info = " + guard.ELEMENT_INFO_JS + "; return " + """ [...document.querySelectorAll('input,textarea,[contenteditable=""],[contenteditable="true"]')].some(e =>
  e.getClientRects().length && !e.readOnly && !['hidden','submit','button','reset','checkbox','radio','image','color','range'].includes(e.type)
  && ((e.isContentEditable ? e.innerText : e.value) || '').trim() && !info(e).search); }"""


def close_done(window: str) -> dict[str, Any]:
    """A replay of a batch is done: close its window, one per row would pile up. A form it filled and did not send stays for the user."""
    def go(w):
        page, end = _require_page(w), time.monotonic() + browser_settings().action_timeout_ms / 1000
        while w.sending and time.monotonic() < end:  # closing now would cut off a save; many forms are emptied only after it
            page.wait_for_timeout(30)
        _settle(w, page)
        return ok({"left": bool(w.sending or page.evaluate(_LEFT_JS))})

    try:
        left = _run(window, go)["data"]["left"]
    except Exception:
        left = True  # cannot tell: leave it to the user
    return close(window, handover=None if left else False)


def close(window: str = "main", handover: bool | None = None) -> dict[str, Any]:
    """handover (default: CHOPPER_SCREENS_HANDOVER): leave the page open for the Chopper app to keep until the user
    closes it; False closes the page now."""
    global _PICTURES
    with _WLOCK:
        w = _WINDOWS.pop(window, None)
        if not _WINDOWS:
            _PICTURES = _Pictures()
    if w is None:
        return ok({"closed": [], "window": window})

    stuck, tid = _stuck(w), _read_meta(w.key).get("target_id")
    if stuck and tid and not w.extension:
        close_target(tid)  # its thread does not answer: from outside, which usually ends the call as well

    def go():
        _follow(w) if w.context else None  # it may be handed over: the tab the user last saw is the one to keep
        keep = not stuck and (_can_hand_over(w) if handover is None else handover and _can_hand_over(w))
        _drop_connection(w, keep_page=keep)
        if keep and w.extension:  # already in the user's Chrome: nothing for the Chopper app to take over
            return ok({"closed": [], "handed_over": [w.name], "note": "the tab stays open in the user's Chrome"})
        if keep:
            _write_meta(w.key, handed=True)
            _HANDED.append(w.key)
            return ok({"closed": [], "handed_over": [w.name],
                       "note": "the window stays open in the Chopper app until the user closes it"})
        return ok({"closed": [w.name]})
    try:
        out = w.exec.submit(go).result(timeout=browser_settings().close_stuck_s if stuck else browser_settings().op_timeout_s)
    except Exception as exc:
        out = err(Code.BROWSER, f"closing window '{window}' failed: {exc}")
    w.exec.shutdown(wait=False)
    for t in usertasks.all_tasks():
        if t.screen == f"browser:{w.key}" and t.state not in usertasks.FINAL:
            usertasks.cancel(t.id)
    paths = (frame_file(w.key),) if _read_meta(w.key).get("handed") else (frame_file(w.key), meta_file(w.key))
    for path in paths:
        for _ in range(20):
            try:
                path.unlink(missing_ok=True)
                break
            except OSError:  # Windows: the app is reading it this moment. Left there, a page's picture stayed on disk and its tile said "busy"
                time.sleep(.05)
    engine.GRAPHS.pop(w.graph_key, None)
    engine.FINGERPRINTS.pop(w.graph_key, None)
    return out


def finish_job() -> list[str]:
    """The job is over: hand every window over. Returns the keys of those still open since the last job. An extension tab
    stays connected, so that the app can still close it when the user says so."""
    global _PICTURES
    for name, w in list(_WINDOWS.items()):
        if w.extension and _can_hand_over(w):
            w.finished = True
            _write_meta(w.key, finished=True)
            _HANDED.append(w.key)
        else:
            close(name)
    _PICTURES = _Pictures()
    keys = list(dict.fromkeys(_HANDED))
    _HANDED.clear()
    return keys


def close_finished(key: str) -> bool:
    """The Chopper app: close a window of a finished job, wherever it is by now (still handed over, or kept by the app)."""
    if close_by_user(kept_key(key))["ok"]:
        return True
    meta = _read_meta(key)  # the same key can meanwhile be a new window of the same agent: leave that alone
    return bool((meta.get("handed") or meta.get("finished")) and close_by_user(key)["ok"])


def _kept_name(key: str) -> str:
    return f"kept-{key}"[:40]


def kept_key(key: str) -> str:
    """The key a handed-over window gets when this process takes it over."""
    return f"{os.getpid()}_{_kept_name(key)}"


def _still_there(target_id: str | None) -> bool:
    port = _port_alive()
    if not port or not target_id:
        return False
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as r:
            return any(t["id"] == target_id for t in json.load(r))
    except OSError:
        return False


def adopt(key: str) -> str | None:
    """The Chopper app: take over a window another Chopper process handed over (or left behind when it died) and
    keep streaming it as its own, until the user closes it. Returns the new window name."""
    meta = _read_meta(key)
    tid = meta.get("target_id")
    meta_file(key).unlink(missing_ok=True)
    frame_file(key).unlink(missing_ok=True)
    if not _still_there(tid):  # looked for in the browser it took 10 s each, and the windows that are open waited behind it
        return None
    name = _kept_name(key)
    with _WLOCK:
        w = _WINDOWS[name] = _Window(name)
    w.adopt_tid = tid
    out = _run(name, lambda w: (_page(w), ok({}))[1])
    if not out["ok"]:  # the page is gone (closed meanwhile)
        close(name, handover=False)
        return None
    return name


def handed_keys(ended: Callable[[], None] = lambda: None) -> list[str]:
    """Windows of other processes waiting for the Chopper app: handed over, or their process has exited. ended() is called
    when a process that has windows now ends later."""
    import psutil

    out = []
    for meta in LOGS_DIR.glob("browser_*.json"):
        key = meta.stem[len("browser_"):]
        data = _read_meta(key)
        if data.get("pid") == os.getpid() or data.get("closed_by_user"):
            continue
        if data.get("extension"):
            if data.get("pid"):
                when_ended(data["pid"], ended)
            if data.get("pid") and not psutil.pid_exists(data["pid"]):
                for path in (meta, frame_file(key)):  # its tab stays in the user's Chrome
                    path.unlink(missing_ok=True)
            continue
        if data.get("pid"):
            when_ended(data["pid"], ended)
        if data.get("handed") or (data.get("pid") and not psutil.pid_exists(data["pid"])):
            out.append(key)
    return out


def close_by_user(key: str) -> dict[str, Any]:
    """The Chopper app's x on a browser screen: this process's window closes now; another process's page is closed in
    the shared browser and that process is told the user closed it on its next call."""
    for name, w in list(_WINDOWS.items()):
        if w.key == key:
            return close(name, handover=False)
    meta = _read_meta(key)
    if not meta.get("target_id") and not meta.get("extension"):
        return err(Code.BROWSER, "unknown browser window", {"key": key})
    _write_meta(key, closed_by_user=True)
    closed = bridge.close_tab(key) if meta.get("extension") else close_target(meta["target_id"])
    frame_file(key).unlink(missing_ok=True)
    return ok({"closed": closed})


def shutdown() -> None:
    """Server cleanup: close this process's windows, then the shared browser if this process launched it.

    shortcut: the owner's exit also closes other processes' windows (they reconnect and relaunch on their next call);
    upgrade to a detached, reference-counted browser if that bites.
    """
    for name in list(_WINDOWS):
        try:
            close(name)
        except RuntimeError:
            pass  # interpreter exit: executors already gone
    if _OWNER:
        try:
            _OWNER_EXEC.submit(_close_owner).result(timeout=30)
        except Exception:
            pass
