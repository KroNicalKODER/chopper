"""Chopper as an app: `python -m chopper` starts the Chopper app (screens, runs, versions, terminal, agent chat)
and opens it in the default browser; if it already runs, only the page opens. `--quit` ends it (the uninstaller uses it).
The MCP server still runs separately for outside hosts (`-m chopper.mcp.server`)."""
import http.client
import json
import sys
import threading
import time

from .core.paths import BUNDLED, LOGS_DIR, WORKSPACE_ROOT
from .viewer import settings


def _ask(method: str, path: str) -> dict | None:
    try:
        c = http.client.HTTPConnection("127.0.0.1", settings.PORT, timeout=3)
        c.request(method, path, "{}" if method == "POST" else None,
                  {"X-Chopper": "1", "Content-Type": "application/json"})
        return json.loads(c.getresponse().read())
    except (OSError, ValueError):
        return None


def _quit() -> None:
    """End the app; the installer's copy (it has a Python of its own) also closes the screens handed to the user and whatever else still runs its files."""
    import psutil

    from .surfaces.browser import bridge
    from .surfaces.desktop import sessions
    from .viewer.server import close_screen
    me = psutil.Process()
    keep = {me.pid, *(p.pid for p in me.parents())}

    def ours() -> list[psutil.Process]:
        return [p for p in psutil.process_iter(["exe"]) if p.pid not in keep and p.info["exe"]
                and p.info["exe"].lower().startswith(sys.prefix.lower() + "\\")]

    if BUNDLED:
        bridge.unregister()  # or Chrome starts it again while its files are replaced; the next start registers it
        for marker in sessions.HANDED_DIR.glob("*.json"):
            close_screen({"desktop": marker.stem})
    if (_ask("GET", "/api/first-run") or {}).get("home") == str(WORKSPACE_ROOT):  # not another copy on the same port
        _ask("POST", "/api/quit")
    if BUNDLED:
        deadline = time.monotonic() + settings.QUIT_WAIT_S
        while ours() and time.monotonic() < deadline:
            time.sleep(0.5)
        for p in ours():
            try:
                p.kill()
            except psutil.Error:
                pass


def run() -> None:
    if sys.stderr is None:  # started from the Start menu (pythonw.exe): no console
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(LOGS_DIR / "app.log", "a", encoding="utf-8", buffering=1)
    if "--quit" in sys.argv:
        _quit()
    elif "home" in (_ask("GET", "/api/first-run") or {}):
        _ask("POST", "/api/open")  # the running app opens it itself: the key never leaves it
    else:
        from .viewer.lock import open_page
        from .viewer.server import main
        threading.Timer(1.0, open_page).start()
        main()


if __name__ == "__main__":
    run()
