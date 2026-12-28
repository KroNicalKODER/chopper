"""File arrival checks: the browser-to-desktop handoff point."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ...core.errors import Code
from ...core.paths import DOWNLOADS_DIR
from ...core.result import err, ok

POLL_INTERVAL = 0.5
STABLE_CHECKS = 2
PARTIAL_SUFFIXES = (".crdownload", ".part", ".tmp", ".partial")


def _newest(pattern: str, base: Path) -> Path | None:
    exact = base / pattern  # a name such as "report[1].csv" is no pattern
    found = []
    for p in [exact] if exact.is_file() else base.glob(pattern):
        try:
            if p.is_file() and not p.name.lower().endswith(PARTIAL_SUFFIXES):
                found.append((p.stat().st_mtime, p))
        except FileNotFoundError:
            pass  # renamed as we looked: a download that just finished
    return max(found)[1] if found else None


def wait_for_file(
    pattern: str,
    timeout: float = 120.0,
    base_dir: str | None = None,
    stable_checks: int = STABLE_CHECKS,
) -> dict[str, Any]:
    base = Path(base_dir).resolve() if base_dir else DOWNLOADS_DIR
    if Path(pattern).is_absolute():  # Path.glob rejects absolute patterns
        base, pattern = Path(pattern).parent, Path(pattern).name
    deadline = time.time() + timeout
    last_size = -1
    stable = 0
    found: Path | None = None

    while time.time() < deadline:
        found = _newest(pattern, base)
        if found is not None:
            try:
                info = found.stat()
            except FileNotFoundError:
                continue
            size = info.st_size
            # A size that stopped changing is the only cheap signal that a
            # download finished; a growing file must never be handed off.
            stable = stable + 1 if size == last_size and size > 0 else 0
            last_size = size
            if stable >= stable_checks:
                return ok(
                    {
                        "path": str(found),
                        "size_bytes": size,
                        "changed_s_ago": round(time.time() - info.st_mtime, 1),
                        "base_dir": str(base),
                        "pattern": pattern,
                    },
                    evidence=[str(found)],
                    resolved_by="glob_size_stable",
                )
        time.sleep(POLL_INTERVAL)

    return err(
        Code.TIMEOUT,
        f"no stable file matched {pattern!r} within {timeout}s",
        {
            "base_dir": str(base),
            "pattern": pattern,
            "partial_match": str(found) if found else None,
            "last_size_bytes": last_size if last_size >= 0 else None,
        },
        resolved_by="glob_size_stable",
    )
