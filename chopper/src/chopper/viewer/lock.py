"""Who may use the Chopper app's page: only a browser the app itself opened.

The app opens the browser with a one-time key; the page answers with a cookie that every later request needs. Both live in
this process's memory only, so nothing on disk can be read or changed to get in, and a restart starts anew. Any program may
ask the app to open the page (POST /api/open): the page then opens in the user's browser and the caller gets no key.
Not covered: a program under the same Windows account that reads the browser's cookies or its command line in that moment.
"""
from __future__ import annotations

import secrets
import threading
import time
import webbrowser
from http.cookies import CookieError, SimpleCookie

from . import settings

COOKIE = f"chopper_{settings.PORT}"  # browsers share cookies between ports
STREAM_KEY = secrets.token_urlsafe(24)  # live desktops come from the machine's other name, where the cookie is not sent
_session = secrets.token_urlsafe(32)
_keys: dict[str, float] = {}  # one-time key -> valid until
_guard = threading.Lock()


def open_page() -> None:
    """Open the page in the user's browser."""
    url = f"http://127.0.0.1:{settings.PORT}/"
    if settings.LOCK:
        key = secrets.token_urlsafe(24)
        with _guard:
            _keys[key] = time.monotonic() + settings.LOCK_KEY_S
        url += f"?key={key}"
    webbrowser.open(url)


def redeem(key: str) -> str | None:
    """The cookie header for a one-time key, which is then used up."""
    now = time.monotonic()
    with _guard:
        until = _keys.pop(key, 0.0)
        for old in [k for k, t in _keys.items() if t < now]:
            del _keys[old]
    return f"{COOKIE}={_session}; Path=/; HttpOnly; SameSite=Strict" if until > now else None


def known(cookie_header: str | None) -> bool:
    """The request comes from a browser the app opened."""
    if not settings.LOCK:
        return True
    try:
        sent = SimpleCookie(cookie_header or "").get(COOKIE)
    except CookieError:
        return False
    return sent is not None and secrets.compare_digest(sent.value.encode(), _session.encode())


def stream_ok(key: str) -> bool:
    return not settings.LOCK or secrets.compare_digest(key.encode(), STREAM_KEY.encode())
