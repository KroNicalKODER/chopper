"""Local vault access for redaction (read-only).

The vault DB (data/vault.db, DB.md D9-D11) holds the user's personal values,
DPAPI-encrypted per field. Only the user edits it through Chopper's security
dialog; no tool or agent writes here. Redaction needs two things from it:
the saved values (to exact-match and placeholder them on the way out) and
key -> value resolution (to substitute a reference just before execution).

If the DB does not exist yet, every accessor returns empty. That is a valid
state: redaction still runs its detector layers, there just are no saved
values to match.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from ..paths import VAULT_DB

# key substring -> presidio entity type, so a saved value gets the right placeholder.
_KEY_ETYPE = [
    ("email", "EMAIL_ADDRESS"),
    ("phone", "PHONE_NUMBER"), ("mobile", "PHONE_NUMBER"),
    ("address", "ADDRESS"), ("street", "ADDRESS"),
    ("card", "CREDIT_CARD"),
    ("iban", "IBAN_CODE"),
    ("name", "PERSON"),
    ("ssn", "US_SSN"), ("pan", "IN_PAN"), ("aadhaar", "IN_AADHAAR"),
    ("dob", "DATE_OF_BIRTH"), ("birth", "DATE_OF_BIRTH"),
]


REF_RE = re.compile(r"\{\{vault:([a-z0-9][a-z0-9._-]{0,63})\}\}")  # {{vault:key}}: resolved in process, never a value


def signature(db_path: Path = VAULT_DB) -> tuple[float, ...]:
    """Changes whenever the vault is written (WAL mode writes land in the -wal file first)."""
    return tuple(p.stat().st_mtime if p.exists() else 0.0 for p in (db_path, db_path.with_name(db_path.name + "-wal")))


def _etype_for_key(key: str) -> str:
    low = key.lower()
    return next((et for sub, et in _KEY_ETYPE if sub in low), "PERSON")


def _decrypt(ciphertext: bytes) -> str | None:
    try:
        import win32crypt
        _desc, data = win32crypt.CryptUnprotectData(ciphertext, None, None, None, 0)
        return data.decode("utf-8")
    except Exception:
        return None  # not decryptable here (different user/machine) -> cannot match, skip


class Vault:
    """Read-only snapshot of the local vault. Values never leave the process."""

    def __init__(self, items: dict[str, tuple[str, str]]):
        self._by_key = items  # key -> (value, etype)

    @staticmethod
    def load(db_path: Path = VAULT_DB) -> "Vault":
        items: dict[str, tuple[str, str]] = {}
        if db_path.exists():
            try:
                con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                try:
                    for key, category, cipher in con.execute("SELECT key, category, ciphertext FROM vault_item"):
                        value = _decrypt(cipher)
                        if value:
                            items[key] = (value, "SECRET" if category == "credential" else _etype_for_key(key))
                finally:
                    con.close()
            except sqlite3.Error:
                pass  # malformed/locked -> treat as empty; detectors still run
        return Vault(items)

    def saved_values(self) -> list[tuple[str, str]]:
        """(value, entity_type), longest first so the matcher prefers whole values."""
        return sorted(self._by_key.values(), key=lambda ve: -len(ve[0]))

    def get(self, key: str) -> str | None:
        item = self._by_key.get(key)
        return item[0] if item else None

    def __bool__(self) -> bool:
        return bool(self._by_key)
