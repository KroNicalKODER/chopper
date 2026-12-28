"""Redaction config. Env-var driven, matching the style of core/paths.py."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.environ.get(name)
    return [p.strip() for p in raw.split(",") if p.strip()] if raw else list(default)


# Engine-generated identifiers: never PII, and replay needs them verbatim.
# Free-text keys (title, name, value, stdout, message, path, argv) stay redacted.
_DEFAULT_STRUCTURAL_KEYS = [
    "session_id", "run_id", "step_id", "run_dir", "desktop", "resolved_by", "evidence_level",
    "ref", "start_ref", "relation", "direction", "handoff_id", "task_id", "batch", "worker_id",
    "class", "class_name", "control_type", "automation_id", "verified_by", "rule", "risk",
    "css", "mark",
]

# Deterministic layers never need a model; "presidio" needs spaCy en_core_web_lg.
_DEFAULT_LAYERS = ["vault_norm", "context", "known_secrets", "rarity", "presidio"]
_DETERMINISTIC = {"vault_norm", "context", "known_secrets", "rarity"}


@dataclass(frozen=True)
class RedactionConfig:
    enabled: bool = True
    layers: list[str] = field(default_factory=lambda: list(_DEFAULT_LAYERS))
    spacy_model: str = "en_core_web_lg"
    rarity_min_len: int = 12
    rarity_max_cpt: float = 2.59
    presidio_threshold: float = 0.3
    propagate_min_len: int = 4
    # Fail closed: if "presidio" is enabled but the model can't load, raise at the
    # boundary instead of emitting un-NER'd text. Set false to degrade to the
    # deterministic layers only (secrets/vault still redacted, PII names may leak).
    require_ner: bool = True
    structural_keys: frozenset[str] = frozenset(_DEFAULT_STRUCTURAL_KEYS)
    # Text the model already has (its own tool arguments, the user's chat lines in this file) is not NER-masked back to it
    known_terms: bool = True
    known_terms_file: str = ""

    @property
    def deterministic_layers(self) -> list[str]:
        return [l for l in self.layers if l in _DETERMINISTIC]

    @property
    def wants_presidio(self) -> bool:
        return "presidio" in self.layers

    @staticmethod
    def from_env() -> "RedactionConfig":
        return RedactionConfig(
            enabled=_env_bool("CHOPPER_REDACT_ENABLED", True),
            layers=_env_list("CHOPPER_REDACT_LAYERS", _DEFAULT_LAYERS),
            spacy_model=os.environ.get("CHOPPER_REDACT_SPACY_MODEL", "en_core_web_lg"),
            rarity_min_len=int(os.environ.get("CHOPPER_REDACT_RARITY_MIN_LEN", "12")),
            rarity_max_cpt=float(os.environ.get("CHOPPER_REDACT_RARITY_MAX_CPT", "2.59")),
            presidio_threshold=float(os.environ.get("CHOPPER_REDACT_PRESIDIO_THRESHOLD", "0.3")),
            propagate_min_len=int(os.environ.get("CHOPPER_REDACT_PROPAGATE_MIN_LEN", "4")),
            require_ner=_env_bool("CHOPPER_REDACT_REQUIRE_NER", True),
            structural_keys=frozenset(_env_list("CHOPPER_REDACT_STRUCTURAL_KEYS", _DEFAULT_STRUCTURAL_KEYS)),
            known_terms=_env_bool("CHOPPER_REDACT_KNOWN_TERMS", True),
            known_terms_file=os.environ.get("CHOPPER_REDACT_KNOWN_TERMS_FILE", ""),
        )
