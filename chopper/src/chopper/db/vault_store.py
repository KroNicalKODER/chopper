"""Vault writer (DB.md D9-D11, D30). Called only by the Chopper app's Vault view, never by an agent tool.
Values go in DPAPI-encrypted and never come back out of here; reading values is core/redaction/vault.py's job."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from sqlalchemy import select

from ..core.paths import VAULT_DB
from .engine import make_engine, make_sessionmaker, upgrade
from .vault_models import VaultItem

KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
CATEGORIES = ("personal", "credential")
MAX_VALUE = 4096


def _session(path: Path):
    upgrade("vault", path)
    return make_sessionmaker(make_engine(path))()


def _encrypt(value: str) -> bytes:
    import win32crypt
    return win32crypt.CryptProtectData(value.encode("utf-8"), "chopper-vault", None, None, None, 0)


def list_items(path: Path = VAULT_DB) -> list[dict[str, Any]]:
    """Keys, labels and categories only: never values."""
    with _session(path) as s:
        return [{"key": i.key, "label": i.label, "category": i.category, "updated_at": i.updated_at}
                for i in s.scalars(select(VaultItem).order_by(VaultItem.key))]


def set_item(key: str, label: str, category: str, value: str, path: Path = VAULT_DB) -> None:
    if not KEY_RE.fullmatch(key):
        raise ValueError("key: lowercase letters, digits, '.', '_' or '-', up to 64 characters")
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {CATEGORIES}")
    if not value or len(value) > MAX_VALUE:
        raise ValueError(f"value must be 1-{MAX_VALUE} characters")
    with _session(path) as s, s.begin():
        item = s.scalar(select(VaultItem).where(VaultItem.key == key))
        if item is None:
            s.add(VaultItem(key=key, label=label.strip() or key, category=category, ciphertext=_encrypt(value)))
        else:
            item.label, item.category, item.ciphertext = label.strip() or key, category, _encrypt(value)


def delete_item(key: str, path: Path = VAULT_DB) -> bool:
    with _session(path) as s, s.begin():
        item = s.scalar(select(VaultItem).where(VaultItem.key == key))
        if item is not None:
            s.delete(item)
        return item is not None
