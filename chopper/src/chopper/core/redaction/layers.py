"""Span-based redaction layers, ported from the approved notebook eval
(notebooks/redaction_eval.ipynb, Findings section 14).

Each layer is a pure function text -> [Span]. A single resolver applies them:
longest span wins, ties go to the higher-priority layer, existing placeholders
are never re-redacted. Placeholders are stable {{TYPE_n}} within a session.
"""
from __future__ import annotations

import csv
import math
import re
from collections import Counter
from typing import Callable, NamedTuple


class Span(NamedTuple):
    start: int
    end: int
    etype: str
    layer: str
    canonical: str | None = None  # vault matches: the saved value the placeholder resolves to


# layer -> precedence when two spans are the same length (lower wins)
LAYER_PRIORITY = {
    "vault_norm": 0,
    "context": 1,
    "known_secrets": 2,
    "rarity": 4,
    "presidio": 5,
}

_PH_RE = re.compile(r"\{\{([A-Z_]+_\d+(?:\.(?:first|last))?)\}\}|<([A-Z_]+_\d+)>")  # .first/.last: parts of a person's name


class PlaceholderMap:
    """Local-only, per-session map. Same value -> same placeholder for the session.
    Never leaves the process; the real values are only used for inbound resolution."""

    def __init__(self) -> None:
        self.by_value: dict[str, str] = {}
        self.by_ph: dict[str, str] = {}
        self.counters: Counter = Counter()
        self.lossy = False  # a vault match resolved a format variant to its canonical value

    def placeholder(self, value: str, etype: str) -> str:
        if value not in self.by_value:
            self.counters[etype] += 1
            ph = f"{etype}_{self.counters[etype]}"
            self.by_value[value] = "{{" + ph + "}}"
            self.by_ph[ph] = value
        return self.by_value[value]

    def resolve(self, text: str) -> str:
        return _PH_RE.sub(lambda m: self._value(m.group(1) or m.group(2)) or m.group(0), text)

    def _value(self, ph: str) -> str | None:
        """shortcut: the first word is the first name, the rest the last name; a name written the other way round needs asking."""
        ph, _, part = ph.partition(".")
        value = self.by_ph.get(ph)
        if not part or value is None:
            return value
        first, _, last = " ".join(value.split()).partition(" ")
        return (first if part == "first" else last) if last and ph.startswith("PERSON_") else None

    def unknown_placeholders(self, text: str) -> list[str]:
        return [g for m in _PH_RE.finditer(text) if self._value(g := (m.group(1) or m.group(2))) is None]


def _overlaps(s: int, e: int, spans: list[tuple[int, int]]) -> bool:
    return any(s < b and a < e for a, b in spans)


def resolve_spans(text: str, spans: list[Span], propagate_min_len: int = 4) -> list[Span]:
    """Longest span wins, ties to higher-priority layer; placeholders untouched."""
    taken = [m.span() for m in _PH_RE.finditer(text)]
    clean = []
    for sp in spans:
        s, e = sp.start, sp.end
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s and not _overlaps(s, e, taken):
            clean.append(sp._replace(start=s, end=e))
    clean.sort(key=lambda sp: (-(sp.end - sp.start), LAYER_PRIORITY.get(sp.layer, 9), sp.start))
    acc: list[Span] = []
    for sp in clean:
        if not _overlaps(sp.start, sp.end, [(a.start, a.end) for a in acc]):
            acc.append(sp)
    for sp in list(acc):  # propagate to other exact occurrences (e.g. a profile-path user name)
        val = text[sp.start:sp.end]
        if len(val) < propagate_min_len or val.isdigit():
            continue
        for m in re.finditer(r"(?<!\w)" + re.escape(val) + r"(?!\w)", text):
            if not _overlaps(m.start(), m.end(), [(a.start, a.end) for a in acc] + taken):
                acc.append(Span(m.start(), m.end(), sp.etype, sp.layer + "+prop", sp.canonical))
    return sorted(acc)


def apply_spans(text: str, spans: list[Span], pmap: PlaceholderMap) -> str:
    for sp in sorted(spans, key=lambda sp: -sp.start):
        orig = text[sp.start:sp.end]
        if sp.canonical is not None and sp.canonical != orig:
            pmap.lossy = True
        text = text[:sp.start] + pmap.placeholder(sp.canonical or orig, sp.etype) + text[sp.end:]
    return text


# --------------------------------------------------------------------------
# Context layer (deterministic, Chopper-specific). Ported from notebook 9.2.
# --------------------------------------------------------------------------
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_KEY_SUBSTR = ("pass", "pwd", "secret", "token", "apikey", "accesskey", "privatekey", "credential", "auth")
_KEY_FALSE_SEGS = {"author", "authors", "passthrough", "bypass", "compass", "passage", "passenger", "tokenizer", "tokenizers",
                   "passed", "passing", "passion", "secretary", "authorized", "authorised", "authority", "authorities"}
_KEY_DENY_LAST = {"url", "uri", "endpoint", "host", "path", "file", "dir", "type", "mode", "enabled", "ttl", "expiry",
                  "expires", "timeout", "length", "limit", "name", "count", "min", "max", "helper", "provider", "method",
                  "scheme", "policy", "header", "error", "exception", "warning"}


def secret_key_kind(key: str) -> str | None:
    segs = [s.lower() for s in re.split(r"[_.\-\s/:]+", _CAMEL.sub(" ", key)) if s]
    if not segs or segs[-1] in _KEY_DENY_LAST:
        return None
    flat = "".join(s for s in segs if s not in _KEY_FALSE_SEGS)
    if not any(p in flat for p in _KEY_SUBSTR):
        return None
    if "pass" in flat or "pwd" in flat:
        return "PASSWORD"
    if "token" in flat or "auth" in flat:
        return "TOKEN"
    return "API_KEY"


_PH_FULL = re.compile(r"""(?ix)^(?:
    null|none|nil|undefined|true|false
  | \$\{[^}]*\} | \$[A-Za-z_]\w* | \$env:[A-Za-z_]\w* | %[A-Za-z_]\w*%
  | <[^<>]*> | \{\{.*\}\} | \{[^{}]*\}
  | \*+ | x{3,} | •+
  | changeme | change_me | your[-_ ]?[\w-]+ | example | placeholder | dummy | replace[-_]?me | todo | secret | password
)$""")
_PH_CONTAINS = ("os.environ", "getenv(", "process.env.", "$env:", "${")
_CODE_EXPR = re.compile(r"^[A-Za-z_][\w.]*\(.*\)$|^[A-Za-z_]\w*(\.\w+)+$")
_TYPE_NAMES = {"str", "int", "bool", "bytes", "float", "string", "number", "boolean", "any", "object", "dict", "list", "none"}


def is_reference(val: str, quoted: bool, kind: str, key: str = "") -> bool:
    if "passport" in key.lower() and not re.search(r"\d", val):  # a country or yes/no; a passport number stays hidden
        return True
    if not val.strip() or _PH_FULL.match(val) or any(c in val for c in _PH_CONTAINS):
        return True
    if not quoted and _CODE_EXPR.match(val):
        return True
    if not quoted and (val.lower() in _TYPE_NAMES or val.lower() == key.lower().strip("'\"") or len(val) < 4):
        return True
    if kind != "PASSWORD" and (re.fullmatch(r"\d{1,5}", val) or re.fullmatch(r"\d+(ms|s|m|h|d)", val)):
        return True
    if key.lower() in ("pwd", "oldpwd") and re.match(r"^(/|~|[A-Za-z]:\\)", val):
        return True
    return False


def _strip_unbalanced(val: str) -> str:
    while val and val[-1] in ")]}" and val.count(val[-1]) > val.count({")": "(", "]": "[", "}": "{"}[val[-1]]):
        val = val[:-1]
    return val


_SCHEME_PREFIX = re.compile(r"(?i)^(bearer|basic|token|digest)\s+")


def _value_span(text, vstart, raw, kind, key, out, layer="context"):
    quoted = len(raw) >= 2 and raw[0] in "\"'" and raw[-1] == raw[0]
    if quoted:
        vstart, raw = vstart + 1, raw[1:-1]
    else:
        nxt = text[vstart + len(raw): vstart + len(raw) + 1]
        if nxt in ("'", '"') and raw.lower() in ("f", "r", "b", "u", "rb", "br", "fr", "rf"):
            return
        raw = _strip_unbalanced(raw)
        if raw.lower() in ("bearer", "basic", "token", "digest"):
            return
    m = _SCHEME_PREFIX.match(raw)
    if m:
        vstart, raw = vstart + m.end(), raw[m.end():]
    if not is_reference(raw, quoted, kind, key):
        out.append(Span(vstart, vstart + len(raw), kind, layer))


_KV_RE = re.compile(r"""(?<![\w.\-$])(?P<key>[A-Za-z_][\w.\-]*)["']?[ \t]*(?P<sep>:=|=|:)(?!=)[ \t]*(?P<val>"(?:[^"\\\n]|\\.)*"|'[^'\n]*'|[^\s;,'"]+)""")
_PS_TABLE_RE = re.compile(r"(?m)^[ \t]*(?P<key>[A-Z][A-Z0-9_]*[A-Z0-9])[ \t]{2,}(?P<val>\S[^\n]*?)[ \t]*$")
_USERINFO_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://(?P<user>[^\s:/@]*):(?P<pw>[^\s/]+)@(?=[\w\[])")
_FLAG_RE = re.compile(r"""(?<![\w-])(?P<flag>--password|--passwd|--token|--api-key|--secret|--requirepass)(?:=|\s+|', ')['"]?(?P<val>[^\s'"]+)""")
_USERFLAG_RE = re.compile(r"""(?<![\w-])(?:-u|--user)(?:=|\s+|', ')['"]?(?P<user>[^\s:'"]+):(?P<pw>[^\s'"]+)""")
_MYSQL_P_RE = re.compile(r"""(?<![\w-])-p(?P<val>[^\s'"]+)""")
_AUTHZ_RE = re.compile(r"""(?i)\bauthorization["']?[ \t]*[:=][ \t]*["']?(?:bearer|basic|token|digest)[ \t]+(?P<val>[^\s"',;]+)""")
_PEM_RE = re.compile(r"-----BEGIN (?P<kind>[A-Z ]*)PRIVATE KEY-----\r?\n(?P<body>.*?)\r?\n-----END (?P=kind)PRIVATE KEY-----", re.S)
# ConvertTo-SecureString '...', sshpass -p, net use /user:X <pw> (held-out gaps)
_SECURESTRING_RE = re.compile(r"""(?i)ConvertTo-SecureString\s+(?:-String\s+)?['"](?P<val>[^'"]+)['"]""")
_SSHPASS_RE = re.compile(r"""(?<![\w-])sshpass\s+-p\s*['"]?(?P<val>[^\s'"]+)""")
_NETUSE_RE = re.compile(r"""(?i)/user:\S+\s+(?P<val>\S+)""")
_AZURE_KEY_RE = re.compile(r"""(?i)AccountKey=(?P<val>[^;\s]+)""")

_UIA_VAL = re.compile(r"""\bvalue\s*=\s*"(?P<v1>[^"]*)"|"value"\s*:\s*"(?P<v2>[^"]*)\"""", re.I)
_UIA_LABEL = re.compile(r"""\bname\s*=\s*"(?P<l1>[^"]*)"|"name"\s*:\s*"(?P<l2>[^"]*)"|^\s*[A-Za-z]+\s+"(?P<l3>[^"]*)\"""", re.I)
_UIA_ISPW = re.compile(r"""(?i)["']?\bis_?password["']?\s*[=:]\s*["']?true""")
_UIA_LABEL_MAP = [
    (re.compile(r"(?i)pass(?!eng|ion|ed\b|ing\b|age)|\bpin\b|\botp\b|\bcvv\b|\bcvc\b"), "PASSWORD"),
    (re.compile(r"(?i)\b(user ?name|login|logon|account)\b"), "USERNAME"),
    (re.compile(r"(?i)\b(full|first|last|sur)\s*name\b|cardholder"), "PERSON"),
    (re.compile(r"(?i)e-?mail"), "EMAIL_ADDRESS"),
    (re.compile(r"(?i)phone|mobile"), "PHONE_NUMBER"),
    (re.compile(r"(?i)card\s*number"), "CREDIT_CARD"),
    (re.compile(r"(?i)date of birth|\bdob\b|birth\s*date"), "DATE_OF_BIRTH"),
    (re.compile(r"(?i)address|street|city|post\s*code|zip"), "ADDRESS"),
]


def _uia_spans(text: str) -> list[Span]:
    out, off = [], 0
    for line in text.splitlines(keepends=True):
        vm = _UIA_VAL.search(line)
        if vm:
            g = "v1" if vm.group("v1") is not None else "v2"
            val, vs = vm.group(g), off + vm.start(g)
            lm = _UIA_LABEL.search(line)
            label = next((x for x in (lm.groups() if lm else ()) if x is not None), "")
            etype = "PASSWORD" if _UIA_ISPW.search(line) else next((t for rx, t in _UIA_LABEL_MAP if rx.search(label)), None)
            if etype and val.strip() and not ("passport" in label.lower() and not re.search(r"\d", val)):
                out.append(Span(vs, vs + len(val), etype, "context"))
        off += len(line)
    return out


_MAC_RE = re.compile(r"(?<![0-9A-Fa-f:-])[0-9A-Fa-f]{2}([-:])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}(?![-:]?[0-9A-Fa-f])"
                     r"|(?<![0-9A-Fa-f.])[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}(?![0-9A-Fa-f.])")
_US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK "
              "OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
_ADDR_RES = [
    re.compile(r"\b\d{1,6}[A-Za-z]?\s+(?:[A-Z][a-z]+\.?\s+){1,4}(?:Street|St|Avenue|Ave|Road|Rd|Terrace|Ter|Lane|Ln|Boulevard"
               r"|Blvd|Drive|Dr|Court|Ct|Way|Place|Pl|Close|Crescent|Parkway|Highway|Hwy)\b\.?(?:,\s*(?:Apt|Suite|Unit|Flat|#)\s*\w+)?"),
    re.compile(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+)*,\s*(?:" + "|".join(_US_STATES) + r")\s+\d{5}(?:-\d{4})?\b"),
    re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b"),        # UK postcode
    re.compile(r"\b[A-Z][a-z]+\s*[-,]\s*[1-9]\d{5}\b"),          # Indian city - PIN
    re.compile(r"\b[A-Z][a-zäöüß]+(?:straße|strasse|str\.?)\s+\d{1,4}\b"),  # German street-first
]
_PROFILE_RE = re.compile(r"""(?i)\b[A-Z]:\\(?:Users|Documents and Settings)\\(?P<w>[^\\/:*?"'<>|\s]+)|(?<![\w.])/(?:home|Users)/(?P<p>[^/\s'"`:]+)""")
_PROFILE_SKIP = {"public", "default", "default user", "all users", "defaultuser0", "administrator", "root"}


def context_spans(text: str) -> list[Span]:
    out: list[Span] = []
    pos = 0
    while (m := _KV_RE.search(text, pos)):  # rescan inside each value: nested "Conn": "...;Password=..;"
        kind = secret_key_kind(m.group("key"))
        if kind:
            _value_span(text, m.start("val"), m.group("val"), kind, m.group("key"), out)
        pos = m.start("val") + 1 if m.group("val")[:1] in ("'", '"') else m.end()
    for m in _PS_TABLE_RE.finditer(text):
        kind = secret_key_kind(m.group("key"))
        if kind:
            _value_span(text, m.start("val"), m.group("val"), kind, m.group("key"), out)
    for m in _USERINFO_RE.finditer(text):
        if not is_reference(m.group("pw"), True, "PASSWORD"):
            out.append(Span(m.start("pw"), m.end("pw"), "PASSWORD", "context"))
    for m in _FLAG_RE.finditer(text):
        kind = "PASSWORD" if "pass" in m.group("flag") else "API_KEY" if "key" in m.group("flag") or "secret" in m.group("flag") else "TOKEN"
        if m.group("val").isalpha() and _zipf(m.group("val")) >= 5.0:
            continue  # prose like "Using --password via the CLI"
        _value_span(text, m.start("val"), m.group("val"), kind, m.group("flag"), out)
    for m in _USERFLAG_RE.finditer(text):
        if not is_reference(m.group("pw"), True, "PASSWORD"):
            out.append(Span(m.start("pw"), m.end("pw"), "PASSWORD", "context"))
        out.append(Span(m.start("user"), m.end("user"), "USERNAME", "context"))
    off = 0
    for line in text.splitlines(keepends=True):
        if re.search(r"\bmysql(dump|admin)?\b", line):
            for m in _MYSQL_P_RE.finditer(line):
                out.append(Span(off + m.start("val"), off + m.end("val"), "PASSWORD", "context"))
        off += len(line)
    for rx, kind in ((_AUTHZ_RE, "TOKEN"), (_SECURESTRING_RE, "PASSWORD"), (_SSHPASS_RE, "PASSWORD"),
                     (_NETUSE_RE, "PASSWORD"), (_AZURE_KEY_RE, "API_KEY")):
        for m in rx.finditer(text):
            if not is_reference(m.group("val"), False, kind):
                out.append(Span(m.start("val"), m.end("val"), kind, "context"))
    for m in _PEM_RE.finditer(text):
        out.append(Span(m.start("body"), m.end("body"), "PRIVATE_KEY", "context"))
    out += _uia_spans(text)
    for m in _MAC_RE.finditer(text):
        if re.sub(r"[-:.]", "", m.group(0)).lower() not in ("000000000000", "ffffffffffff"):
            out.append(Span(m.start(), m.end(), "MAC_ADDRESS", "context"))
    for rx in _ADDR_RES:
        out += [Span(m.start(), m.end(), "ADDRESS", "context") for m in rx.finditer(text)]
    for m in _PROFILE_RE.finditer(text):
        g = "w" if m.group("w") is not None else "p"
        if m.group(g).lower() not in _PROFILE_SKIP:
            out.append(Span(m.start(g), m.end(g), "USERNAME", "context"))
    return out


# --------------------------------------------------------------------------
# Known-prefix secret rules (ported from the gitleaks/betterleaks rule set).
# Replaces the detect-secrets runtime dep, which added 0 recall in the eval.
# --------------------------------------------------------------------------
_KNOWN_SECRET_RES = [
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                               # AWS access key id
    re.compile(r"\bghp_[A-Za-z0-9]{36}\b"),                            # GitHub PAT (classic)
    re.compile(r"\bgithub_pat_[A-Za-z0-9]{22}_[A-Za-z0-9]{59}\b"),     # GitHub PAT (fine-grained)
    re.compile(r"\bgh[oprsu]_[A-Za-z0-9]{36}\b"),                      # other GitHub tokens
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{20}\b"),                       # GitLab PAT
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),                  # Slack
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{80,}\b"),                     # Anthropic
    re.compile(r"\bsk-proj-[A-Za-z0-9_\-]{20,}\b"),                    # OpenAI project
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),                            # OpenAI (classic)
    re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{24,}\b"),       # Stripe
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),                         # Google API key
    re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),                            # npm
    re.compile(r"\bpypi-[A-Za-z0-9_\-]{16,}\b"),                       # PyPI
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),  # JWT
]


def known_secret_spans(text: str) -> list[Span]:
    return [Span(m.start(), m.end(), "SECRET", "known_secrets")
            for rx in _KNOWN_SECRET_RES for m in rx.finditer(text)]


# --------------------------------------------------------------------------
# Rarity filter ("rare, not random"). Ported from notebook 9.3.
# --------------------------------------------------------------------------
def _cand_re(min_len: int) -> re.Pattern:
    return re.compile(r"[A-Za-z0-9+/_\-.~!@#$%^&*]{" + str(min_len) + r",}")
_HEX_RE = re.compile(r"[0-9a-fA-F]+")
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_EMAIL_RE = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_PUBLIC_BLOCK_RE = re.compile(r"-----BEGIN (?:CERTIFICATE|[A-Z ]*PUBLIC KEY)-----.*?-----END [A-Z ]+-----", re.S)
# benign high-rarity forms that are not secrets (k8s names, wheels, SIDs, 0x, SHAs after @/-)
_SID_RE = re.compile(r"S-\d-(?:\d+-){2,}\d+")
_HEXADDR_RE = re.compile(r"0x[0-9A-Fa-f]{6,}")
_PODNAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+-[a-z0-9]{5,10}")
_FILENAME_RE = re.compile(r"\w[\w.\-]+\.(?:whl|zip|tar|gz|tgz|7z|exe|msi|msix|dll|js|ts|py|map|png|jpe?g|gif|"
                          r"webp|pdf|woff2?|txt|json|jsonl|log|csv|md|xml|html?|ya?ml|toml|ini|docx?|xlsx?|pptx?|"
                          r"mp[34]|wav|heic|svg|bmp|tiff?|webm|mov|eml|ics|rtf|od[tsp])")
# "INV-2026-10-0042", "NC-2027-1154": the usual marks of invoices, orders and the like, or a few letters, a year and a counter;
# a phone or social security number is never meant
_DOCNUMBER_RE = re.compile(r"(?<![\w-])(?:INV|INVOICE|BILL|REC|PO|SO|ORD|ORDER|QUO|EST|REF|SKU|RE|RG|[A-Z]{1,5}(?=-(?:19|20)\d\d-))(?:-\d{1,6})+(?![\w-])")
# "8 18.69 149.52", "3 1.061,30 3.183,90": quantity, price and amount of an invoice line
_AMOUNTS_RE = re.compile(r"(?:[1-9]\d{0,3} )?(?:\d{1,3}(?:,\d{3})+|\d{1,6})\.\d\d(?: (?:\d{1,3}(?:,\d{3})+|\d{1,6})\.\d\d)*"
                         r"|(?:[1-9]\d{0,3} )?(?:\d{1,3}(?:\.\d{3})+|\d{1,6}),\d\d(?: (?:\d{1,3}(?:\.\d{3})+|\d{1,6}),\d\d)*")
_AMOUNT_HEADER_RE = re.compile(r"(?i)^(19|20)\d{2}$|amount|total|revenue|sales|turnover|price|cost|sum|tax|profit|budget|betrag|umsatz|preis|summe"
                               r"|金額|売上|合計")


def _in_amount_column(text: str, at: int) -> bool:
    """A value in a table with a heading row (CSV), under a heading that names an amount or a year."""
    top, start = text.lstrip("\ufeff\r\n").split("\n", 1)[0].rstrip("\r"), text.rfind("\n", 0, at) + 1
    cut = max(",;\t", key=top.count)
    if not start or cut not in top:
        return False
    head, column = next(csv.reader([top], delimiter=cut)), len(next(csv.reader([text[start:at] + "x"], delimiter=cut))) - 1
    return column < len(head) and bool(_AMOUNT_HEADER_RE.search(head[column].strip()))


# Chopper's own run folders / session ids / desktop names (core/paths.py, desktop/session.py)
_CHOPPER_ID_RE = re.compile(r"(?:\d{8}_\d{6}_)?(?:Chopper_)?sess_[0-9a-f]{12}|\d{8}_\d{6}_[a-z0-9_]+")
_SHORTCUT_RE = re.compile(r"(?:(?:Ctrl|Alt|Shift|Win|Cmd|Meta)\+)+[\w.\-]+")


def _zipf(word: str) -> float:
    import wordfreq
    return wordfreq.zipf_frequency(word, "en")


def _classes(tok: str) -> int:
    return sum([any(c.islower() for c in tok), any(c.isupper() for c in tok), any(c.isdigit() for c in tok),
                any(not c.isalnum() for c in tok)])


_LINK_ID_RE = re.compile(r"(?i)[?&](?:pid|lid|sku|asin|item_?id|product_?id|variant)=$")  # which product a shop's link opens
_SEARCH_RE = re.compile(r"(?i)[?&](?:q|k|s|query|search|searchtext|search_query|keywords?|term|text)=$")  # words somebody searched for in a link


def _plain_words(tok: str) -> bool:
    """"Logitech+MX+Master+9X": short words and model numbers joined as links join them; a key comes in longer pieces."""
    parts = [x for x in re.split(r"[+&\-]|%[0-9A-Fa-f]{2}", tok) if x]
    return len(parts) > 1 and all(x.isalpha() and len(x) <= 20 and x[1:].islower() or x.isalnum() and len(x) <= 7 for x in parts)


def _benign_kind(tok: str, text: str, start: int, public_blocks) -> str | None:
    before = text[max(0, start - 40):start]
    if _LINK_ID_RE.search(before):
        return "product_id"
    if _SEARCH_RE.search(before) and _plain_words(tok):
        return "search_words"
    if _HEX_RE.fullmatch(tok) and (7 <= len(tok) <= 40 or len(tok) in (64, 128)):
        return "hex_digest"
    if re.match(r"(?i)sha(1|256|384|512)-", tok) or re.search(r"(?i)sha(1|256|384|512):$", before) or re.search(r"(?i)integrity", before):
        return "digest_sri"
    if _UUID_RE.fullmatch(tok):
        return "uuid"
    if _SID_RE.fullmatch(tok):
        return "windows_sid"
    if _HEXADDR_RE.fullmatch(tok):
        return "hex_address"
    if _FILENAME_RE.fullmatch(tok):
        return "filename"
    if _CHOPPER_ID_RE.fullmatch(tok):
        return "chopper_id"
    if _SHORTCUT_RE.fullmatch(tok):
        return "shortcut"
    # release/package names: lowercase, hyphen-joined, carrying a dotted version
    # (kubectl-1.31.2-windows-amd64, etl-core-4.2.0). Secrets don't look like this.
    if re.fullmatch(r"[a-z][a-z0-9]*(?:[.\-][a-z0-9]+)+", tok) and re.search(r"\d+\.\d+", tok):
        return "release_name"
    if re.search(r"[@\-]$", before) and _HEX_RE.fullmatch(tok):
        return "sha_ref"
    if _DOCNUMBER_RE.fullmatch(tok):
        return "document_number"
    if _PODNAME_RE.fullmatch(tok) and not any(c.isupper() for c in tok):
        return "k8s_name"
    if re.search(r";base64,$", before):
        return "data_uri"
    if re.search(r"\bssh-(rsa|ed25519|dss|ecdsa\S*) $", before):
        return "ssh_public_key"
    if any(a <= start < b for a, b in public_blocks):
        return "public_pem"
    if not re.search(r"[A-Za-z]", tok):
        return "no_letters"
    if re.match(r"\d{4}-\d{2}-\d{2}T\d{2}", tok):
        return "timestamp"
    if re.match(r"^v?\d+(\.\d+)+", tok):
        return "version"
    if text[max(0, start - 1):start + 2] == "://" or text[start:start + 2] == "//" or _EMAIL_RE.fullmatch(tok):
        return "url_email"
    if _classes(tok) < 2:
        return "single_class"
    return None


def make_rarity_layer(min_len: int, max_cpt: float) -> Callable[[str], list[Span]]:
    import tiktoken
    enc = tiktoken.get_encoding("cl100k_base")
    cand_re = _cand_re(min_len)

    def cpt(tok: str) -> float:
        return len(tok) / max(1, len(enc.encode(tok)))

    def rarity_spans(text: str) -> list[Span]:
        public_blocks = [m.span() for m in _PUBLIC_BLOCK_RE.finditer(text)]
        taken = [m.span() for m in _PH_RE.finditer(text)]
        out = []
        for m in cand_re.finditer(text):
            tok = m.group(0).rstrip(".")
            if len(tok) < min_len or _overlaps(m.start(), m.start() + len(tok), taken):
                continue
            if _benign_kind(tok, text, m.start(), public_blocks):
                continue
            if cpt(tok) <= max_cpt:
                out.append(Span(m.start(), m.start() + len(tok), "SECRET", "rarity"))
        return out

    return rarity_spans


# --------------------------------------------------------------------------
# Presidio span post-filter (tuned). Ported from notebook 9.4.
# The analyzer call lives in engine.py; this filters its raw results.
# --------------------------------------------------------------------------
APP_ALLOW_LIST = ["Microsoft Edge", "Edge", "Outlook", "Microsoft Teams", "Teams", "Notepad", "PowerShell", "Windows", "Excel", "Excel Workbook",
                  "Microsoft Excel", "Microsoft Word",
                  "Windows PowerShell", "Chrome", "Google Chrome", "Visual Studio Code", "Adobe Acrobat Reader",
                  "Linux", "GNU/Linux", "Ubuntu", "Debian", "Fedora", "macOS", "Darwin",
                  "LinkedIn", "GitHub", "GitLab"]
_ALL_CAPS_SNAKE = re.compile(r"[A-Z0-9]+(?:_[A-Z0-9]+)+")
_DEFAULT_HOST = re.compile(r"(DESKTOP|LAPTOP|WIN)-[A-Z0-9]{5,}")
_NER_BAD_CHARS = re.compile(r"[\d=_\\/@:;|<>{}\[\]#$%*+~]")
_TITLE_SEP = re.compile(r"\n| - | – | \| ")


def tuned_filter(text: str, results, base: int = 0, layer: str = "presidio") -> list[Span]:
    out = []
    for r in results:
        s, e = base + r.start, base + r.end
        frag = text[s:e]
        s += len(frag) - len(frag.lstrip())
        e -= len(frag) - len(frag.rstrip())
        frag = text[s:e]
        if not frag or _ALL_CAPS_SNAKE.fullmatch(frag) or _DEFAULT_HOST.fullmatch(frag):
            continue
        if r.entity_type in ("PERSON", "LOCATION", "NRP"):
            if _NER_BAD_CHARS.search(frag):
                continue
            cut = _TITLE_SEP.search(frag)
            if cut:
                e = s + cut.start()
                frag = text[s:e]
            if not re.search(r"[A-Z][a-z]", frag):
                continue
        if r.entity_type == "PHONE_NUMBER" and re.search(r"\s{2,}", frag):
            continue
        # an amount in a table ("12730,16890") is not a phone number
        if r.entity_type == "PHONE_NUMBER" and (len(re.sub(r"\D", "", frag)) < 7 or re.fullmatch(r"[\d.]+", frag) and _in_amount_column(text, s)):
            continue
        if r.entity_type == "PHONE_NUMBER" and _AMOUNTS_RE.fullmatch(frag) and not re.match(r"[\d.,]", text[e:]):
            continue
        if any(m.start() <= s and e <= m.end() for m in _DOCNUMBER_RE.finditer(text, max(0, s - 40), e + 10)):
            continue
        # signed HRESULT/Win32 codes (COMError: -2147220991) are not phone numbers
        if r.entity_type == "PHONE_NUMBER" and re.fullmatch(r"\(?-\d{9,10}", frag) or (
                r.entity_type == "PHONE_NUMBER" and re.fullmatch(r"\d{9,10}", frag) and text[s - 1:s] == "-"):
            continue
        if r.entity_type == "IP_ADDRESS" and re.fullmatch(r"0\.0\.0\.0|127(\.\d{1,3}){3}|::1?|\[::1?\]", frag):
            continue
        if r.entity_type == "EMAIL_ADDRESS":
            m = _EMAIL_RE.search(frag)
            if not m:
                continue
            s, e = s + m.start(), s + m.end()
            if re.search(r"://[^\s/@]*:\S*$", text[max(0, s - 200):s]):
                continue
        out.append(Span(s, e, r.entity_type, layer))
    return out


# --------------------------------------------------------------------------
# Vault normalization. Ported from notebook 9.5.
# --------------------------------------------------------------------------
_SEP2 = r"[\s\-\.\(\)/]*"
_STREET_SYN = [("Street", "St"), ("Avenue", "Ave"), ("Road", "Rd"), ("Lane", "Ln"), ("Drive", "Dr")]


def _text_rx(value: str) -> str:
    parts = []
    for w in value.split():
        syn = next(((a, b) for a, b in _STREET_SYN if w.rstrip(".").lower() in (a.lower(), b.lower())), None)
        parts.append(rf"(?:{syn[0]}|{syn[1]})\.?" if syn else re.escape(w))
    return r"\s+".join(parts)


def vault_norm_patterns(saved: list[tuple[str, str]]) -> list[tuple[re.Pattern, str, str]]:
    """(pattern, canonical, etype); canonical is the saved value the placeholder resolves to."""
    pats: list[tuple[re.Pattern, str, str]] = []
    for value, etype in saved:
        digits = re.sub(r"\D", "", value)
        if etype == "PHONE_NUMBER" or (len(digits) >= 7 and len(digits) >= 0.6 * len(re.sub(r"\s", "", value))):
            alts = [_SEP2.join(digits)] + ([_SEP2.join(digits[-10:])] if len(digits) > 10 else [])
            prefix = r"(?:\+\d{1,3}[\s.\-]?)?\(?" if etype == "PHONE_NUMBER" else ""
            pats.append((re.compile(r"(?<![\d+])" + prefix + "(?:" + "|".join(alts) + r")(?!\d)"), value, etype))
        elif etype == "EMAIL_ADDRESS":
            pats.append((re.compile(r"(?<![\w.+\-])" + re.escape(value) + r"(?![\w\-])", re.I), value, etype))
        elif etype == "PERSON":
            w = value.split()
            pats.append((re.compile(r"\b" + r"\s+".join(map(re.escape, w)) + r"\b", re.I), value, etype))
            if len(w) >= 2:
                pats.append((re.compile(r"\b" + re.escape(w[-1]) + r"\s*,\s*" + r"\s+".join(map(re.escape, w[:-1])) + r"\b", re.I), value, etype))
        elif etype == "IBAN_CODE":
            pats.append((re.compile(r"\s*".join(map(re.escape, re.sub(r"\s", "", value))), re.I), value, etype))
        elif etype == "ADDRESS":
            comps = [c.strip() for c in value.split(",")]
            for i in range(len(comps)):
                for j in range(i + 1, len(comps) + 1):
                    sub = ", ".join(comps[i:j])
                    if len(sub.split()) >= 2 or re.search(r"\d", sub):
                        rx = r",\s*".join(_text_rx(c) for c in comps[i:j])
                        pats.append((re.compile(r"\b" + rx + r"(?![\w])", re.I), sub, etype))
        else:
            pats.append((re.compile(re.escape(value), re.I), value, etype))
    return pats


def make_vault_norm_layer(saved: list[tuple[str, str]]) -> Callable[[str], list[Span]]:
    patterns = vault_norm_patterns(saved)

    def vault_norm_spans(text: str) -> list[Span]:
        return [Span(m.start(), m.end(), e, "vault_norm", canon)
                for pat, canon, e in patterns for m in pat.finditer(text)]

    return vault_norm_spans
