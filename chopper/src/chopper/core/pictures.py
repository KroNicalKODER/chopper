"""Page pictures (B26): the agent sees a web page as an image only on sites the user allowed.

A picture cannot be redacted, so the user decides per site, in the Chopper app: for one job (every window of that agent,
kept in surfaces/browser), or always (kept here). Only the user's click writes this file.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from urllib.parse import urlparse

from .paths import DATA_DIR
from .settings import browser_settings


def _file() -> Path:
    return Path(browser_settings().picture_sites_file or DATA_DIR / "page_pictures.json")


def site(url: str) -> str | None:
    """The exact host (without www.): another subdomain is another site and asks again."""
    parts = urlparse(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    return host if host and parts.scheme in ("http", "https") else None


def always() -> list[str]:
    try:
        sites = json.loads(_file().read_text(encoding="utf-8"))["sites"]
        return sorted(s for s in sites if isinstance(s, str))
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _save(sites: set[str]) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps({"sites": sorted(sites)}), encoding="utf-8")
    os.replace(tmp, path)


def allow(name: str) -> None:
    _save({*always(), name})


def remove(name: str) -> bool:
    sites = set(always())
    if name not in sites:
        return False
    _save(sites - {name})
    return True


if __name__ == "__main__":
    assert site("https://www.Instagram.com/x?y=1") == "instagram.com" and site("https://a.b.com:8443/") == "a.b.com"
    assert site("https://instagram.com@evil.com/") == "evil.com"
    assert site("about:blank") is None and site("file:///c:/x") is None and site("data:text/html,x") is None
    print("pictures self-check: PASS")
