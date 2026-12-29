"""What an installed Chopper downloads once, on its first start: the redaction model and, without Google Chrome, Chromium.

Until the model is there redaction refuses to return anything (require_ner), so nothing leaks while it downloads. In a
developer checkout nothing is downloaded: the README's commands do it.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.request
import zipfile
from pathlib import Path

from .osys import MAC, NO_WINDOW, WINDOWS, file_lock
from .paths import INSTALLED, MODELS_DIR, WORKSPACE_ROOT
from .redaction.config import RedactionConfig
from .settings import browser_settings, first_run_settings

_lock = threading.Lock()
_state: dict = {"running": False, "step": "", "done_mb": 0, "total_mb": 0, "error": ""}


def _need_model() -> bool:
    cfg = RedactionConfig.from_env()
    return cfg.enabled and cfg.wants_presidio and importlib.util.find_spec(cfg.spacy_model) is None


def _need_chromium() -> bool:
    if browser_settings().mode == "chrome" or browser_settings().channel:
        return False
    import playwright
    listed = json.loads((Path(playwright.__file__).parent / "driver/package/browsers.json").read_text(encoding="utf-8"))
    revision = next(b["revision"] for b in listed["browsers"] if b["name"] == "chromium")
    cache = Path(os.environ["LOCALAPPDATA"]) if WINDOWS else Path.home() / ("Library/Caches" if MAC else ".cache")
    root = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or cache / "ms-playwright")
    return not (root / f"chromium-{revision}" / "INSTALLATION_COMPLETE").exists()


def _model() -> None:
    cfg = first_run_settings()
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    part, digest = MODELS_DIR / "model.part", hashlib.sha256()
    try:
        with urllib.request.urlopen(cfg.model_url, timeout=cfg.timeout_s) as r, part.open("wb") as f:
            _state["total_mb"] = int(r.headers.get("Content-Length") or 0) // 2**20
            while chunk := r.read(2**20):
                f.write(chunk)
                digest.update(chunk)
                _state["done_mb"] += 1
        if digest.hexdigest() != cfg.model_sha256:
            raise ValueError("the downloaded file is damaged or not the expected one")
        _state["step"] = "Unpacking the privacy model"
        fresh = MODELS_DIR / "unpacking"
        shutil.rmtree(fresh, ignore_errors=True)
        with zipfile.ZipFile(part) as z:
            z.extractall(fresh)
        for item in sorted(fresh.iterdir(), key=lambda p: not p.name.endswith(".dist-info")):  # the package itself last
            shutil.rmtree(MODELS_DIR / item.name, ignore_errors=True)
            item.rename(MODELS_DIR / item.name)
        fresh.rmdir()
    finally:
        part.unlink(missing_ok=True)
    importlib.invalidate_caches()


def _chromium() -> None:
    out = subprocess.run([sys.executable, "-m", "playwright", "install", "--no-shell", "chromium"], capture_output=True,
                         text=True, errors="replace", creationflags=NO_WINDOW)
    if out.returncode:
        raise RuntimeError(out.stderr.strip()[-300:] or f"exit code {out.returncode}")


def _run() -> None:
    try:
        # the app and an agent's server may both be started for the first time: one downloads, the other waits
        with file_lock(MODELS_DIR.parent / "first_run.lock", first_run_settings().other_wait_s):
            importlib.invalidate_caches()
            for need, step, fetch in ((_need_model, "Downloading the privacy model", _model),
                                      (_need_chromium, "Downloading the browser (Chromium)", _chromium)):
                if need():
                    _state.update(step=step, done_mb=0, total_mb=0)
                    fetch()
    except Exception as exc:
        _state["error"] = f"{_state['step']} failed: {exc}"
    finally:
        _state["running"] = False


def start() -> None:
    with _lock:
        if not INSTALLED or _state["running"] or not (_need_model() or _need_chromium()):
            return
        _state.update(running=True, error="")
    threading.Thread(target=_run, daemon=True, name="chopper-first-run").start()


def status() -> dict:
    return {**_state, "home": str(WORKSPACE_ROOT), "needed": INSTALLED and (_state["running"] or _need_model() or _need_chromium())}
