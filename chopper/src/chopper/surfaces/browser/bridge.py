"""The Chrome extension's other end (B25). Chrome starts this process (native messaging) for Chopper's extension only.

Chrome extension <-stdin/stdout-> this process <-WebSocket on 127.0.0.1, secret path-> Playwright in a Chopper process.
Each Chopper window is one WebSocket and one tab. The relay answers the browser-level commands itself and passes on only
those of its own tab, so surface.py works the same as with Chopper's own Chrome, and never sees other tabs or cookies.
The address and secret are in data/extension/bridge.json while the extension is connected.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import secrets
import shlex
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from http import HTTPStatus
from pathlib import Path
from typing import Any

from ...core.osys import NO_WINDOW, WINDOWS, python_exe
from ...core.paths import ARTIFACTS_DIR, DATA_DIR, LOGS_DIR
from ...core.settings import browser_settings

HOST_NAME = "com.chopper.bridge"
EXTENSION_ID = "flicfffihedjjhoegbjopejncdacfodd"  # the store's; "key" in extension/manifest.json gives a copy loaded from this PC the same one
EXTENSION_DIR = Path(__file__).resolve().parents[2] / "extension"
HOME = DATA_DIR / "extension"
INFO = HOME / "bridge.json"
ACCEPTED = HOME / "accepted.json"  # the user read the risks and turned it on in the Chopper app
_HOSTS = {"darwin": ("Library/Application Support/Google/Chrome", "Library/Application Support/Chromium"),
          "linux": (".config/google-chrome", ".config/chromium")}  # where the browsers look for native hosts; Windows: registry
_REG = tuple(rf"HKCU\Software\{b}\NativeMessagingHosts\{HOST_NAME}" for b in (r"Google\Chrome", "Chromium"))
_MAX_TO_CHROME = 1024 * 1024  # Chrome's limit for one message from a native host


# -- used by the other Chopper processes -------------------------------------------

def _ask(path: str) -> dict[str, Any] | None:
    try:
        info = json.loads(INFO.read_text(encoding="utf-8"))
        with urllib.request.urlopen(f"http://127.0.0.1:{info['port']}/{info['token']}/{path}", timeout=3) as r:
            return {**json.loads(r.read()), "port": info["port"], "token": info["token"]}
    except (OSError, ValueError, KeyError):
        return None


def status() -> dict[str, Any] | None:
    """{version, browser, tabs} of the connected extension, None without one (or when it is switched off)."""
    return _ask("status") if browser_settings().extension and ACCEPTED.exists() else None


def endpoint(key: str) -> str | None:
    info = status()
    return f"ws://127.0.0.1:{info['port']}/{info['token']}/tab/{key}" if info else None


def close_tab(key: str) -> bool:
    return bool((_ask(f"close/{key}") or {}).get("closed"))


def _host_files() -> list[Path]:
    return [Path.home() / d / "NativeMessagingHosts" / f"{HOST_NAME}.json" for d in _HOSTS.get(sys.platform, ())]


def register() -> None:
    """Let Chrome start this bridge for Chopper's extension (current user only). reg.exe: the Store's Python writes its
    registry changes to a private copy Chrome does not see."""
    HOME.mkdir(parents=True, exist_ok=True)
    esc = lambda v: str(v).replace("%", "%%")  # noqa: E731
    env = {"CHOPPER_DATA_DIR": DATA_DIR, "CHOPPER_LOGS_DIR": LOGS_DIR, "CHOPPER_ARTIFACTS_DIR": ARTIFACTS_DIR,
           "PYTHONUTF8": "1", **({"PYTHONPATH": p} if (p := os.environ.get("PYTHONPATH")) else {})}
    start = HOME / ("bridge.bat" if WINDOWS else "bridge.sh")
    if WINDOWS:
        start.write_text("@echo off\n" + "".join(f'set "{k}={esc(v)}"\n' for k, v in env.items())
                         + f'"{esc(python_exe())}" -m chopper.surfaces.browser.bridge\n', encoding="utf-8")
    else:
        start.write_text("#!/bin/sh\n" + "".join(f"export {k}={shlex.quote(str(v))}\n" for k, v in env.items())
                         + f"exec {shlex.quote(python_exe())} -m chopper.surfaces.browser.bridge\n", encoding="utf-8")
        start.chmod(0o700)
    manifest = HOME / f"{HOST_NAME}.json"
    manifest.write_text(json.dumps({"name": HOST_NAME, "description": "Chopper", "path": str(start), "type": "stdio",
                                    "allowed_origins": [f"chrome-extension://{i}/" for i in
                                                        (EXTENSION_ID, *browser_settings().extension_ids)]}, indent=2),
                        encoding="utf-8")
    for key in _REG if WINDOWS else ():
        subprocess.run(["reg", "add", key, "/ve", "/t", "REG_SZ", "/d", str(manifest), "/f"], check=True,
                       capture_output=True, creationflags=NO_WINDOW)
    for f in _host_files():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(manifest.read_text(encoding="utf-8"), encoding="utf-8")


def enable() -> None:
    register()
    ACCEPTED.write_text(json.dumps({"at": time.time()}), encoding="utf-8")


def disable() -> None:
    ACCEPTED.unlink(missing_ok=True)
    _ask("quit")
    unregister()


def registered() -> bool:
    if not WINDOWS:
        f = _host_files()[0]
        return f.exists() and json.loads(f.read_text(encoding="utf-8")).get("path") == str(HOME / "bridge.sh")
    out = subprocess.run(["reg", "query", _REG[0], "/ve"], capture_output=True, text=True, errors="replace",
                         creationflags=NO_WINDOW)
    return str(HOME / f"{HOST_NAME}.json").lower() in out.stdout.lower()


def unregister() -> None:
    if registered():  # another copy of Chopper may have taken it over
        for key in _REG if WINDOWS else ():
            subprocess.run(["reg", "delete", key, "/f"], capture_output=True, creationflags=NO_WINDOW)
        for f in _host_files():
            f.unlink(missing_ok=True)


# -- the bridge process ------------------------------------------------------------

class Chrome:
    """The extension, over this process's stdin/stdout."""

    def __init__(self, loop: asyncio.AbstractEventLoop, out) -> None:
        self.loop, self.out = loop, out
        self.ids = itertools.count(1)
        self.waiting: dict[int, asyncio.Future] = {}
        self.hello: dict[str, Any] = {}
        self.relays: dict[int, Relay] = {}  # tab id -> its connection
        self.gone = asyncio.Event()

    async def ask(self, cmd: str, **fields: Any) -> Any:
        n = next(self.ids)
        raw = json.dumps({"id": n, "cmd": cmd, **fields}).encode("utf-8")
        if len(raw) > _MAX_TO_CHROME:
            raise RuntimeError("command too large for the extension")
        fut = self.waiting[n] = self.loop.create_future()
        self.out.write(struct.pack("@I", len(raw)) + raw)
        self.out.flush()
        return await fut

    def read(self, src) -> None:
        """Own thread: Chrome closes stdin when the extension goes away."""
        while len(head := src.read(4)) == 4:
            msg = json.loads(src.read(struct.unpack("@I", head)[0]))
            self.loop.call_soon_threadsafe(self.take, msg)
        self.loop.call_soon_threadsafe(self.gone.set)

    def take(self, msg: dict[str, Any]) -> None:
        if fut := self.waiting.pop(msg.get("id", 0), None):
            if not fut.done():
                fut.set_exception(RuntimeError(msg["error"])) if "error" in msg else fut.set_result(msg.get("result"))
        elif msg.get("event") == "hello":
            self.hello = msg
            self.publish()
        elif relay := self.relays.get(msg.get("tabId", 0)):
            relay.event(msg) if msg["event"] == "cdp" else relay.tab_gone(msg["reason"])

    def publish(self) -> None:
        HOME.mkdir(parents=True, exist_ok=True)
        tmp = INFO.with_suffix(".tmp")
        tmp.write_text(json.dumps({"port": self.port, "token": self.token, "pid": os.getpid()}), encoding="utf-8")
        os.replace(tmp, INFO)


class Relay:
    """One Playwright connection = one Chopper window = one tab."""

    def __init__(self, chrome: Chrome, ws, key: str) -> None:
        self.chrome, self.ws, self.key = chrome, ws, key
        self.tab = 0
        self.info: dict[str, Any] = {}
        self.main = f"tab-{secrets.token_hex(4)}"
        self.pages: set[str] = {self.main}  # sessions of the tab itself (Playwright's own and Chopper's extra ones)
        self.roots: set[str] = set()
        self.fetch = self.main  # who pauses requests: Playwright's own session must not release what the guard holds
        self.closing = False
        self.out: asyncio.Queue = asyncio.Queue()

    def send(self, **msg: Any) -> None:
        self.out.put_nowait(json.dumps({k: v for k, v in msg.items() if v is not None}))

    def event(self, msg: dict[str, Any]) -> None:
        sid = msg.get("sessionId") or (self.fetch if msg["method"].startswith("Fetch.") else self.main)
        self.send(sessionId=sid, method=msg["method"], params=msg.get("params") or {})

    def tab_gone(self, reason: str) -> None:
        if self.info:
            self.send(method="Target.detachedFromTarget",
                      params={"sessionId": self.main, "targetId": self.info["targetId"]})
        if not self.closing:  # the user closed the tab or pressed Cancel on Chrome's bar: the agent is told on its next call
            meta = LOGS_DIR / f"browser_{self.key}.json"
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                meta.write_text(json.dumps({**data, "closed_by_user": True, "gone": reason}), encoding="utf-8")
            except (OSError, ValueError):
                pass
        self.info = {}

    async def root(self, method: str, p: dict[str, Any], sid: str | None) -> dict[str, Any]:
        if method == "Browser.getVersion":
            ua = self.chrome.hello.get("userAgent", "")
            return {"protocolVersion": "1.3", "product": self.chrome.hello.get("browser", "Chrome"), "revision": "",
                    "userAgent": ua, "jsVersion": ""}
        if method == "Target.setAutoAttach" and sid is None:
            opened = await self.chrome.ask(
                "open", key=self.key, teach=self.key.partition("_")[2] == browser_settings().teach_window)
            self.tab, self.info = opened["tabId"], opened["targetInfo"]
            self.chrome.relays[self.tab] = self
            self.send(method="Target.attachedToTarget",
                      params={"sessionId": self.main, "waitingForDebugger": False,
                              "targetInfo": {**self.info, "type": "page", "attached": True}})
            return {}
        if method == "Target.attachToBrowserTarget":
            self.roots.add(new := f"root-{secrets.token_hex(4)}")
            return {"sessionId": new}
        if method == "Target.attachToTarget":
            self.pages.add(new := f"extra-{secrets.token_hex(4)}")
            return {"sessionId": new}
        if method == "Target.detachFromTarget":
            self.pages.discard(p.get("sessionId", ""))
            self.roots.discard(p.get("sessionId", ""))
            return {}
        if method == "Target.getTargetInfo":
            return {"targetInfo": {**self.info, "type": "page", "attached": True}}
        if method == "Target.closeTarget":
            self.closing = True
            await self.chrome.ask("close", tabId=self.tab)
            return {"success": True}
        if method == "Storage.getCookies":
            return {"cookies": []}  # the user's cookies stay in Chrome
        if method in ("Browser.getWindowForTarget", "Browser.getWindowBounds", "Browser.setWindowBounds"):
            state = (p.get("bounds") or {}).get("windowState")
            state = await self.chrome.ask("window", tabId=self.tab, state=state)
            return {"windowId": self.tab, "bounds": {"windowState": state}}
        if method in ("Browser.setDownloadBehavior", "Target.setAutoAttach", "Target.setDiscoverTargets"):
            return {}
        raise RuntimeError(f"{method} is not available through the extension")

    async def handle(self, msg: dict[str, Any]) -> None:
        sid, method, p = msg.get("sessionId"), msg["method"], msg.get("params") or {}
        try:
            on_page = sid is not None and sid not in self.roots
            if not on_page or method.startswith("Browser.") or method in (
                    "Target.getTargetInfo", "Target.closeTarget", "Target.detachFromTarget"):
                result = await self.root(method, p, sid)
            else:
                if method == "Fetch.enable" and sid in self.pages:
                    self.fetch = sid
                child = None if sid in self.pages else sid
                result = await self.chrome.ask("cdp", tabId=self.tab, sessionId=child, method=method, params=p)
            self.send(id=msg["id"], sessionId=sid, result=result or {})
        except Exception as exc:
            self.send(id=msg["id"], sessionId=sid, error={"code": -32000, "message": str(exc)})

    async def run(self) -> None:
        async def writer():
            while True:
                await self.ws.send(await self.out.get())
        w = asyncio.create_task(writer())
        tasks: set[asyncio.Task] = set()
        try:
            async for raw in self.ws:
                t = asyncio.create_task(self.handle(json.loads(raw)))  # starts in order; a slow one holds up no other
                tasks.add(t)
                t.add_done_callback(tasks.discard)
        finally:
            w.cancel()
            self.chrome.relays.pop(self.tab, None)
            if self.info and not self.closing:  # Chopper let go: the tab stays, without the debugger
                await self.chrome.ask("release", tabId=self.tab)


async def serve(src, out) -> None:
    from websockets.asyncio.server import serve as ws_serve

    chrome = Chrome(asyncio.get_running_loop(), out)
    chrome.token = secrets.token_urlsafe(24)

    def parts(path: str) -> list[str] | None:
        got = path.split("/")[1:]
        return got[1:] if got and secrets.compare_digest(got[0].encode(), chrome.token.encode()) else None

    def reply(ws, data: Any):
        response = ws.respond(HTTPStatus.OK, json.dumps(data))
        response.headers["Connection"] = "close"
        return response

    async def gate(ws, request):
        """No secret, or a web page (it always sends Origin): refused before anything is opened."""
        path = parts(request.path)
        if path is None or request.headers.get("Origin"):
            return ws.respond(HTTPStatus.FORBIDDEN, "")
        if path[0] == "status":
            return reply(ws, {"version": chrome.hello.get("version"), "browser": chrome.hello.get("browser"),
                              "tabs": [r.key for r in chrome.relays.values() if r.info]})
        if path[0] == "quit":
            asyncio.get_running_loop().call_later(0.3, chrome.gone.set)
            return reply(ws, {})
        if path[0] == "close":
            relay = next((r for r in chrome.relays.values() if r.key == path[1]), None)
            if relay:
                relay.closing = True
                await chrome.ask("close", tabId=relay.tab)
            return reply(ws, {"closed": bool(relay)})
        return None if path[0] == "tab" and len(path) == 2 else ws.respond(HTTPStatus.NOT_FOUND, "")

    async def connected(ws):
        await Relay(chrome, ws, parts(ws.request.path)[1]).run()

    async with ws_serve(connected, "127.0.0.1", 0, process_request=gate, max_size=None, compression=None,
                        ping_interval=None) as server:
        chrome.port = server.sockets[0].getsockname()[1]
        threading.Thread(target=chrome.read, args=(src,), daemon=True).start()
        await chrome.gone.wait()
    try:
        if json.loads(INFO.read_text(encoding="utf-8")).get("pid") == os.getpid():
            INFO.unlink()
    except (OSError, ValueError):
        pass


if __name__ == "__main__":
    if "--unregister" in sys.argv:
        unregister()
    else:
        src, out = sys.stdin.buffer, sys.stdout.buffer
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(LOGS_DIR / "extension_bridge.log", "a", encoding="utf-8", buffering=1)
        asyncio.run(serve(src, out))
        os._exit(0)  # the reader thread may still sit in a read
