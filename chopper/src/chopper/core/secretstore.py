"""How a vault value is kept. Windows: DPAPI-encrypted in vault.db. macOS and Linux: the value is in the system's own
password store (Keychain, Secret Service) and vault.db holds only its random name there. Never in plain text."""
from __future__ import annotations

import secrets

from .osys import WINDOWS

SERVICE = "chopper-vault"


class NoPasswordStore(ValueError):
    """Shown to the user in the Vault view."""


def _ring():
    from keyring.backend import get_all_keyring

    # 1 or more = keyring's own mark for a safe store; its plain-text and "none" backends are below
    rings = [r for r in get_all_keyring() if r.priority >= 1 and "chainer" not in type(r).__module__]
    if not rings:
        raise NoPasswordStore("this computer has no password store Chopper can use (on Linux: GNOME Keyring or KWallet), "
                              "so nothing was saved")
    return max(rings, key=lambda r: r.priority)


def seal(value: str) -> bytes:
    if WINDOWS:
        import win32crypt
        return win32crypt.CryptProtectData(value.encode("utf-8"), SERVICE, None, None, None, 0)
    name = secrets.token_hex(16)
    _ring().set_password(SERVICE, name, value)
    return name.encode()


def unseal(sealed: bytes) -> str | None:
    """None: not readable here (another user or computer, store locked)."""
    try:
        if WINDOWS:
            import win32crypt
            return win32crypt.CryptUnprotectData(sealed, None, None, None, 0)[1].decode("utf-8")
        return _ring().get_password(SERVICE, sealed.decode())
    except Exception:
        return None


def forget(sealed: bytes) -> None:
    """The entry was deleted or replaced: outside Windows its value is still in the password store."""
    if not WINDOWS:
        try:
            _ring().delete_password(SERVICE, sealed.decode())
        except Exception:
            pass  # already gone, or the store is locked: an unnamed leftover only the user can read
