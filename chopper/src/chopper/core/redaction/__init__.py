"""Chopper redaction: keep the user's personal data and secrets out of
everything that reaches a model/agent, the logs, or stored evidence.

Public API:
    get_redactor()          process-global Redactor (session placeholder map)
    Redactor, RedactionConfig, Vault
    redact(text)            outbound convenience over the default redactor
    redact_argv(argv)       outbound convenience for argv lists
    resolve(text)           inbound: placeholder -> real value, before execution
    deterministic_redactor() a lazy, model-free redactor for hot/low-value paths (logs)

Backward-compat: redact/redact_argv/register_secret/clear_secrets/MASK keep the
old core.redact surface working.
"""
from __future__ import annotations

import threading

from .config import RedactionConfig
from .engine import Redactor, get_redactor
from .vault import Vault

MASK = "***REDACTED***"

__all__ = [
    "RedactionConfig", "Redactor", "Vault", "get_redactor",
    "redact", "redact_argv", "resolve", "resolve_argv",
    "register_secret", "clear_secrets", "deterministic_redactor", "MASK",
]


def redact(text: str | None) -> str | None:
    return get_redactor().redact(text)


def redact_argv(argv: list[str]) -> list[str]:
    return get_redactor().redact_argv(argv)


def resolve(text: str) -> str:
    return get_redactor().resolve(text)


def resolve_argv(argv: list[str]) -> list[str]:
    return get_redactor().resolve_argv(argv)


_det: Redactor | None = None
_det_lock = threading.Lock()


def deterministic_redactor() -> Redactor:
    """Model-free redactor (vault + context + known-secret + rarity, no NER).
    For high-volume or startup paths like logging where loading spaCy is not
    worth it; personal names are not caught here."""
    global _det
    if _det is None:
        with _det_lock:
            if _det is None:
                cfg = RedactionConfig.from_env()
                _det = Redactor(RedactionConfig(
                    enabled=cfg.enabled, layers=cfg.deterministic_layers, spacy_model=cfg.spacy_model,
                    rarity_min_len=cfg.rarity_min_len, rarity_max_cpt=cfg.rarity_max_cpt,
                    presidio_threshold=cfg.presidio_threshold, propagate_min_len=cfg.propagate_min_len,
                    require_ner=False, structural_keys=cfg.structural_keys, known_terms=cfg.known_terms,
                    known_terms_file=cfg.known_terms_file))
    return _det


# -- legacy no-op-ish shims (kept so old callers/self-checks don't break) ----
_literals: set[str] = set()


def register_secret(value: str) -> None:
    """Deprecated: runtime secrets are caught by the context/known-secret layers.
    Kept for compatibility; registered literals are still scrubbed verbatim."""
    if value and len(value) >= 4:
        _literals.add(value)


def clear_secrets() -> None:
    _literals.clear()


if __name__ == "__main__":
    # Deterministic self-check: never needs the spaCy model.
    r = Redactor(RedactionConfig(layers=["context", "known_secrets", "rarity"], require_ner=False))
    import random
    import string
    # made up here: written in the code they set off secret scanners
    made = ["".join(random.Random(i).choices(string.ascii_letters + string.digits, k=9)) for i in range(3)]
    out = r.redact(f'export DB_PASSWORD="{made[0]}"; curl -u bob:{made[1]} https://u:{made[2]}@h.example')
    assert not any(m in out for m in made), out
    assert "{{PASSWORD_" in out, out
    aws = "AKIA" + "1234567890ABCDEF"
    key = r.redact(f"key {aws} plus token ghp_" + "a" * 36)
    assert aws not in key and "{{SECRET_" in key, key
    code = r.redact("token = self._load_token()")  # must not mangle plain code
    assert code == "token = self._load_token()", code
    # inbound round-trip
    ph = out[out.index("{{"):out.index("}}") + 2]
    assert r.resolve(ph) in made, r.resolve(ph)
    try:
        r.resolve("{{PASSWORD_999}}")
    except Exception:
        pass
    else:
        raise AssertionError("unknown placeholder should raise")
    plain = 'Residence and passport: India. Authorized: yes\nEdit "Passport country" value="India"'
    assert r.redact(plain) == plain, r.redact(plain)
    for number in ("passport: Z1234567", 'Edit "Passport number" value="Z1234567"'):
        assert "Z1234567" not in r.redact(number), r.redact(number)
    lines = "Invoice no.: NC-2027-1154\nCoffee beans 8 18.69 149.52\nDesk 160 cm 7 77.79 1,544.53\nStuhl 3 1.061,30 3.183,90"
    assert r.redact(lines) == lines, r.redact(lines)
    print("redaction self-check: PASS")
