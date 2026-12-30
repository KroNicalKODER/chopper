"""Before a push: lines in a folder's git files that look like a secret, plus any private words given. Exit 1 when there are some.
Run: .\\.venv\\Scripts\\python.exe installer\\check_public.py <folder> [private word ...]
"""
import collections
import math
import re
import subprocess
import sys
from pathlib import Path

KNOWN = re.compile(r"AKIA[0-9A-Z]{16}|gh[pousr]_\w{20,}|github_pat_\w{20,}|\bsk-[\w-]{16,}|AIza[\w-]{30,}|xox[abprs]-[\w-]{10,}|eyJ[\w-]{10,}\.[\w-]+"
                   r"|-----BEGIN[A-Z ]*PRIVATE|\w+://[^/\s:@'\"{}]+:[^@\s'\"{}]+@")
ASSIGNED = re.compile(r"(?i)(?:passw(?:or)?d|secret|token|api_?key|credential)\w*[\"']?\s*[:=]\s*[\"']?([\w#!+/.-]*\d[\w#!+/.-]*)")
RANDOM = re.compile(r"[A-Za-z0-9+/]{16,}")
PUBLIC = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A"  # how a public key starts: the extension's, meant to be read
FORMAT = "schemas.openxmlformats.org/officeDocument/2006/relationships"  # Excel's own format names


def entropy(s: str) -> float:
    return -sum(n / len(s) * math.log2(n / len(s)) for n in collections.Counter(s).values())


def suspicious(line: str) -> bool:
    line = re.sub(re.escape(PUBLIC) + r"[\w+/=]*", "", line).replace(FORMAT, "")
    return bool(KNOWN.search(line)) or any(len(v) >= 8 for v in ASSIGNED.findall(line)) or any(
        re.search("[a-z]", w) and re.search("[A-Z]", w) and len(re.findall(r"\d", w)) >= 3 and entropy(w) >= 3.5 for w in RANDOM.findall(line))


def main(folder: str, *private: str) -> int:
    found = 0
    for name in subprocess.run(["git", "-C", folder, "ls-files", "-z"], capture_output=True, text=True, encoding="utf-8", check=True).stdout.split("\0"):
        data = (Path(folder) / name).read_bytes() if name else b"\0"
        if b"\0" in data:
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if suspicious(line) or any(w.lower() in line.lower() for w in private):
                found += 1
                print(f"{name}:{n}: {line.strip()[:140]}")
    print(f"{found} to look at")
    return 1 if found else 0


if __name__ == "__main__":
    fake = "Qw3e" + "R5tY7uI9oP1a"  # self-check
    assert suspicious("export API_TOKEN=" + fake) and suspicious("https://u:" + "pa55word@h.example") and not suspicious("run_20261228_verify_new_tools")
    sys.exit(main(*sys.argv[1:]))
