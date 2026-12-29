"""Shared by probes: a small start file for a stand-in program, as npm installs one (.cmd on Windows, a shell script elsewhere)."""
import sys
from pathlib import Path


def start_file(folder: Path, name: str, script: Path | None = None) -> Path:
    """Starts `script` with this Python; without one it only ends."""
    if sys.platform == "win32":
        f = folder / f"{name}.cmd"
        f.write_text(f'@"{sys.executable}" "{script}" %*\n' if script else "@exit 0\n", encoding="utf-8")
    else:
        f = folder / name
        f.write_text("#!/bin/sh\n" + (f'exec "{sys.executable}" "{script}" "$@"\n' if script else "exit 0\n"), encoding="utf-8")
        f.chmod(0o755)
    return f
