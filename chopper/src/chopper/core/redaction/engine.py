"""Redactor: runs the span layers in one pass, applies them with a single
resolver, and resolves placeholders back to real values for inbound execution.

Outbound (text leaving Chopper toward a model/agent, logs, evidence): redact().
Inbound (a tool argument the agent sends back): resolve()/resolve_argv().

Fail closed: if "presidio" is configured but spaCy can't load, construction with
require_ner=True raises ChopperError, so a boundary returns a structured error
rather than leaking un-NER'd personal names.
"""
from __future__ import annotations

import os
import re
import sys
import threading
from functools import lru_cache

from .. import clips
from ..errors import ChopperError, Code
from . import layers
from .config import RedactionConfig
from .vault import REF_RE, Vault, signature


class Redactor:
    def __init__(self, config: RedactionConfig | None = None, vault: Vault | None = None):
        self.config = config or RedactionConfig.from_env()
        self._vault_sig = None if vault is not None else signature()  # None: a given vault is never reloaded
        self.vault = vault if vault is not None else Vault.load()
        self.pmap = layers.PlaceholderMap()
        self._lock = threading.Lock()
        self._fns: list = []
        self._analyzer = None
        self._presidio_entities: list[str] = []
        self._known: list[str] = []  # normalised texts the model already has
        self._file_known: list[str] = []
        self._file_mtime: float | None = None
        if self.config.enabled:
            self._build()

    # -- construction -------------------------------------------------------
    def _build(self) -> None:
        for name in self.config.layers:
            if name == "vault_norm":
                self._vault_idx = len(self._fns)
                self._fns.append(layers.make_vault_norm_layer(self.vault.saved_values()))
            elif name == "context":
                self._fns.append(layers.context_spans)
            elif name == "known_secrets":
                self._fns.append(layers.known_secret_spans)
            elif name == "rarity":
                self._fns.append(layers.make_rarity_layer(self.config.rarity_min_len, self.config.rarity_max_cpt))
            elif name == "presidio":
                self._build_presidio()

    def _build_presidio(self) -> None:
        # spaCy and Presidio load these if they happen to be installed; unused here, they cost 30 s and 200 MB
        for unused in ("torch", "transformers"):
            sys.modules.setdefault(unused, None)
        try:
            import spacy
            from presidio_analyzer import AnalyzerEngine
            from presidio_analyzer.nlp_engine import NlpEngineProvider
            from presidio_analyzer.predefined_recognizers import (
                InAadhaarRecognizer, InPanRecognizer, UkNinoRecognizer,
            )

            if self.config.spacy_model not in spacy.util.get_installed_models():
                raise RuntimeError(f"spaCy model {self.config.spacy_model!r} is not installed")
            provider = NlpEngineProvider(nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": "en", "model_name": self.config.spacy_model}]})
            analyzer = AnalyzerEngine(nlp_engine=provider.create_engine(), supported_languages=["en"])
            have = set(analyzer.get_supported_entities("en"))
            for rec in (InPanRecognizer(), InAadhaarRecognizer(), UkNinoRecognizer()):
                if not set(rec.supported_entities) & have:
                    analyzer.registry.add_recognizer(rec)
            wanted = {"PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "LOCATION", "CREDIT_CARD", "IBAN_CODE",
                      "IP_ADDRESS", "US_SSN", "IN_PAN", "IN_AADHAAR", "UK_NINO", "CRYPTO"}
            self._analyzer = analyzer
            self._analyze = lru_cache(maxsize=2048)(self._analyze)  # the same labels come back in every result
            self._presidio_entities = sorted(wanted & set(analyzer.get_supported_entities("en")))
            self._fns.append(self._presidio_spans)
        except Exception as exc:
            if self.config.require_ner:
                from .. import first_run
                state = first_run.status()
                if state["running"]:
                    raise ChopperError(Code.INTERNAL, "Chopper is still getting ready (first start): "
                                       f"{state['step'].lower()}, {state['done_mb']} of {state['total_mb']} MB. Nothing was "
                                       "done; tell the user and try again in a minute")
                raise ChopperError(
                    Code.INTERNAL,
                    "redaction NER backend unavailable; refusing to emit un-redacted output "
                    f"(set CHOPPER_REDACT_REQUIRE_NER=false to run deterministic layers only): {exc}",
                )
            # degrade: deterministic layers only (secrets/vault still caught, names may leak)

    def _analyze(self, text: str) -> tuple:
        return tuple(self._analyzer.analyze(text=text, language="en", entities=self._presidio_entities,
                                            score_threshold=self.config.presidio_threshold,
                                            allow_list=layers.APP_ALLOW_LIST))

    def _presidio_spans(self, text: str) -> list[layers.Span]:
        if self._analyzer is None:
            return []
        out = layers.tuned_filter(text, self._analyze(text))
        for m in layers._UIA_VAL.finditer(text):  # names inside value="..." are missed by whole-text NER
            g = "v1" if m.group("v1") is not None else "v2"
            val = m.group(g)
            if len(val.strip()) >= 3:
                out += layers.tuned_filter(text, self._analyze(val), m.start(g))
        known = self._known + self._read_known_file()
        return [sp for sp in out if not _is_known(text[sp.start:sp.end], known)] if known else out

    # -- known terms ----------------------------------------------------------
    def learn(self, text: str | None) -> None:
        """Remember text the model sent us (a tool argument). Placeholders are dropped: their values stay unknown."""
        norm = _norm(layers._PH_RE.sub(" ", text or ""))
        with self._lock:
            if self.config.known_terms and len(norm) >= 2 and norm not in self._known:
                self._known.append(norm)

    def _read_known_file(self) -> list[str]:
        """The user's chat lines (hosted agent only), re-read when the file changes."""
        path = self.config.known_terms_file
        if not (self.config.known_terms and path):
            return []
        try:
            mtime = os.path.getmtime(path)
            if mtime != self._file_mtime:
                with open(path, encoding="utf-8") as f:
                    self._file_known = [n for line in f if len(n := _norm(layers._PH_RE.sub(" ", line))) >= 2]
                self._file_mtime = mtime
        except OSError:
            self._file_known = []
        return self._file_known

    def _refresh_vault(self) -> None:
        """Pick up values the user saved in the Chopper app's Vault view since this process started. Under the lock."""
        if self._vault_sig is None or (sig := signature()) == self._vault_sig:
            return
        self._vault_sig, self.vault = sig, Vault.load()
        if hasattr(self, "_vault_idx"):
            self._fns[self._vault_idx] = layers.make_vault_norm_layer(self.vault.saved_values())

    # -- outbound -----------------------------------------------------------
    def redact(self, text: str | None) -> str | None:
        if not text or not self.config.enabled:
            return text
        with self._lock:
            self._refresh_vault()
            refs = [(m.start(), m.end()) for r in (REF_RE, clips.REF_RE) for m in r.finditer(text)]
            spans = [sp for fn in self._fns for sp in fn(text)
                     if not any(sp.start < b and a < sp.end for a, b in refs)]
            spans = layers.resolve_spans(text, spans, self.config.propagate_min_len)
            return layers.apply_spans(text, spans, self.pmap)

    def redact_argv(self, argv: list[str]) -> list[str]:
        return [self.redact(part) or part for part in argv]

    # -- inbound ------------------------------------------------------------
    def resolve(self, text: str) -> str:
        """Swap {{TYPE_n}} back to the real value for in-process execution.
        Raises if the agent sent a placeholder we never issued."""
        unknown = self.pmap.unknown_placeholders(text)
        if unknown:
            raise ChopperError(Code.POLICY, "unknown redaction placeholder(s) in input",
                               placeholders=sorted(set(unknown)))
        text = self.pmap.resolve(text)
        if REF_RE.search(text):
            with self._lock:
                self._refresh_vault()
                missing = sorted({k for k in REF_RE.findall(text) if self.vault.get(k) is None})
                if missing:
                    raise ChopperError(Code.POLICY, "vault key(s) not in the vault; the user adds them in Mission "
                                                    "Control's Vault view", keys=missing)
                text = REF_RE.sub(lambda m: self.vault.get(m.group(1)), text)
        if clips.FOLDER in text:
            text = text.replace(clips.FOLDER, str(clips.folder()))
        if absent := clips.missing(text):
            raise ChopperError(Code.POLICY, "nothing was copied under this name yet; browser_copy_text first", names=absent)
        return clips.fill(text)  # last: a page's own text must never be looked up as a vault key

    def for_user(self, text: str) -> str:
        """The agent's words as the user reads them: names and places in clear. Secrets and everything from the vault stay hidden."""
        with self._lock:
            self._refresh_vault()
            kept = {v for v, _ in self.vault.saved_values()}

        def show(m):
            ph = m.group(1) or m.group(2)
            value = self.pmap.resolve(m.group(0))
            hidden = ph.rsplit("_", 1)[0] not in _SHOWN or self.pmap.by_ph.get(ph.partition(".")[0]) in kept
            return m.group(0) if hidden else value
        return layers._PH_RE.sub(show, text)

    def resolve_argv(self, argv: list[str]) -> list[str]:
        if any(clips.REF_RE.search(part) for part in argv):
            raise ChopperError(Code.POLICY, "copied text cannot go into a command: a web page wrote it. Give it to the program as "
                                            "data={\"name\": \"{{copied:<name>}}\"} (JSON on its stdin)")
        return [self.resolve(part) for part in argv]


_SHOWN = {"PERSON", "LOCATION", "ORGANIZATION", "NRP", "DATE_TIME", "EMAIL_ADDRESS", "PHONE_NUMBER", "ADDRESS", "URL", "USERNAME"}


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _is_known(span: str, known: list[str]) -> bool:
    """The span appears as whole words inside something the model already has."""
    s = _norm(span)
    if len(s) < 2:
        return False
    pat = re.compile(r"(?<!\w)" + re.escape(s) + r"(?!\w)")
    return any(pat.search(k) for k in known)


_default: Redactor | None = None
_default_lock = threading.Lock()


def get_redactor() -> Redactor:
    """Process-global redactor. One session map for the server process.

    shortcut: a single process-wide placeholder map, not per MCP/desktop session.
    Upgrade to a per-session Redactor when the vault/session wiring lands (DB.md D11).
    """
    global _default
    if _default is None:
        with _default_lock:
            if _default is None:
                _default = Redactor()
    return _default
