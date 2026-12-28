from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# src/chopper/core/paths.py -> chopper/ (package root dir holding pyproject)
CHOPPER_DIR = Path(__file__).resolve().parents[3]
INSTALLED = not (CHOPPER_DIR / "pyproject.toml").exists()  # the installer's copy (installer/), not a source checkout
WORKSPACE_ROOT = Path(os.environ.get("CHOPPER_HOME") or (
    Path(os.environ["LOCALAPPDATA"]) / "Chopper" if INSTALLED else CHOPPER_DIR.parent)).resolve()  # data, logs, artifacts
MODELS_DIR = Path(sys.prefix).parent / "chopper-models"  # installed copy only; on its sys.path (python*._pth)
if INSTALLED:  # shipped, so redaction needs no download of its own
    os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(Path(sys.prefix).parent / "tiktoken"))

ARTIFACTS_DIR = Path(
    os.environ.get("CHOPPER_ARTIFACTS_DIR", str(WORKSPACE_ROOT / "artifacts"))
).resolve()
DOWNLOADS_DIR = ARTIFACTS_DIR / "downloads"
LOGS_DIR = Path(
    os.environ.get("CHOPPER_LOGS_DIR", str(WORKSPACE_ROOT / "logs"))
).resolve()
RUN_SCREENS_DIR = LOGS_DIR / "run_screens"  # run_id.json: the screens a replay uses, for the Chopper app
WATCHED_FILE = LOGS_DIR / "watched"  # touched by the Chopper app while someone looks at its page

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
