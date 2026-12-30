from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# src/chopper/core/paths.py -> chopper/ (package root dir holding pyproject)
CHOPPER_DIR = Path(__file__).resolve().parents[3]
INSTALLED = not (CHOPPER_DIR / "pyproject.toml").exists()  # by pip or the installer, not a source checkout
# the installer's copy (installer/) has a Python of its own; pip's shares one with other programs
BUNDLED = INSTALLED and any(Path(sys.prefix).glob("python*._pth"))


def _user_home() -> Path:
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "Chopper"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Chopper"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "chopper"


WORKSPACE_ROOT = Path(os.environ.get("CHOPPER_HOME") or (
    _user_home() if INSTALLED else CHOPPER_DIR.parent)).resolve()  # data, logs, artifacts
_SHIPPED = Path(sys.prefix).parent if BUNDLED else WORKSPACE_ROOT
MODELS_DIR = _SHIPPED / "chopper-models"  # downloaded on the first start (first_run.py); BUNDLED: on sys.path by python*._pth
if INSTALLED:
    os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(_SHIPPED / "tiktoken"))  # the installer ships it filled
    if not BUNDLED:
        sys.path.append(str(MODELS_DIR))

ARTIFACTS_DIR = Path(
    os.environ.get("CHOPPER_ARTIFACTS_DIR", str(WORKSPACE_ROOT / "artifacts"))
).resolve()
DOWNLOADS_DIR = ARTIFACTS_DIR / "downloads"
LOGS_DIR = Path(
    os.environ.get("CHOPPER_LOGS_DIR", str(WORKSPACE_ROOT / "logs"))
).resolve()
RUN_SCREENS_DIR = LOGS_DIR / "run_screens"  # run_id.json: the screens a replay uses, for the Chopper app
WATCHED_FILE = LOGS_DIR / "watched"  # holds the Chopper app's pid while someone looks at its page
DB_CHANGED = LOGS_DIR / "changed_db"  # touched after every commit: tells the Chopper app at once
DESKTOPS_CHANGED = LOGS_DIR / "changed_desktops"  # touched when a hidden desktop is made

DATA_DIR = Path(os.environ.get("CHOPPER_DATA_DIR", str(WORKSPACE_ROOT / "data"))).resolve()
CHOPPER_DB = Path(os.environ.get("CHOPPER_DB", str(DATA_DIR / "chopper.db"))).resolve()
VAULT_DB = Path(os.environ.get("CHOPPER_VAULT_DB", str(DATA_DIR / "vault.db"))).resolve()


def new_run_id(prefix: str = "run") -> str:
    return f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"


def run_dir(run_id: str) -> Path:
    path = ARTIFACTS_DIR / run_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_dirs() -> None:
    for path in (ARTIFACTS_DIR, DOWNLOADS_DIR, LOGS_DIR):
        path.mkdir(parents=True, exist_ok=True)
