"""Redaction eval: engine-output false positives must stay raw, fake PII/secrets must be masked.

Run: .\\.venv\\Scripts\\python.exe probes\\redaction_eval.py
"""
from __future__ import annotations

import copy
import sys

import os
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from made_up import made_up

from chopper.core.redaction import Redactor
from chopper.core.redaction.boundary import redact_result
from chopper.core.result import err, ok

# Observed false positives (raw values from Chopper tool output, 2026-10-19/20 runs).
FP_TEXT = [
    "Coffee beans, 1 kg 8 18.69 149.52\nDesk 160 cm 7 77.79 1,544.53\nStuhl 3 1.061,30 3.183,90",  # invoice lines, 2026-12-29
    "INVOICE NO: NC-2027-1154",
    r"SHA256 hash of D:\Projects\Chopper 2.0\artifacts\downloads\rfc2324-teapot.txt:",
    "rfc2324-teapot.txt - Notepad",
    "rfc2324-teapot.txt. Unmodified.",
    "Strikethrough (Ctrl+Shift+X)",
    "Clear formatting (Ctrl+Space)",
    "COMError: -2147220991, 'An event was unable to invoke any of the subscribers'",
    "MSAA accDoDefaultAction failed: COMError: (-2147352573, 'Member not found.')",
    r"D:\Projects\Chopper 2.0\artifacts\20261019_230015_sess_5a72949cd270\teapot_on_ghost_desktop.png",
    "Chopper_sess_5a72949cd270",
    "worker did not answer within 45.0s",
]
FP_ENVELOPES = [
    ok({"desktop": "Chopper_sess_2baf1feb6a35", "launcher_pid": 4460,
        "window": {"hwnd": 1443884, "pid": 4460, "title": "Untitled - Paint", "class": "MSPaintApp"}},
       resolved_by="create_process_lpdesktop", evidence_level="unproven"),
    ok({"tree": {"name": "Text editor", "control_type": "Document", "automation_id": "",
                 "class_name": "RichEditD2DPT", "children": [
                     {"name": "", "control_type": "Tab", "automation_id": "Tabs",
                      "class_name": "Microsoft.UI.Xaml.Controls.TabView"},
                     {"name": "", "control_type": "Pane", "class_name": "NotepadTextBox"}]}}),
    err("INTERNAL", "COMError: -2147220991, 'An event was unable to invoke any of the subscribers'"),
]

TOKEN, BLOB, CODE = made_up(20, "token"), made_up(20, "blob"), "4/0" + made_up(28, "code")
AWS, PASSWORD = "AKIA" + made_up(16, "aws").upper(), made_up(6, "password")

# Fake PII/secrets that must still be masked (substring that must disappear).
TP = [
    ("Call 202.456.1111, 01 42 68 53 00 or +49 30 901820", ["456.1111", "68 53", "901820"]),
    ("Contact Priya Raman at priya.raman@example.com", ["priya.raman@example.com", "Priya Raman"]),
    ("Call me on +1 (415) 555-0132 tomorrow", ["555-0132"]),
    ("card 4111 1111 1111 1111 exp 12/29", ["4111 1111 1111 1111"]),
    ("export API_TOKEN=" + TOKEN, [TOKEN]),
    ("key " + AWS, [AWS]),
    (f"curl -u bob:{PASSWORD} https://host.example", [PASSWORD]),
    (r"C:\Users\priyaraman\Documents\report.docx", ["priyaraman"]),
    ("Dear John Smith, your invoice is attached.", ["John Smith"]),
    (f"random blob {BLOB} in output", [BLOB]),
    # adversarial: near the new exemptions
    ("Phone 4155550132 or (415) 555-0199", ["4155550132", "555-0199"]),
    ("Error -1 for user Priya Raman, call 415-555-0177", ["Priya Raman", "555-0177"]),
    ("Ctrl+Shift+X pressed; token ghp_" + "a" * 36, ["ghp_" + "a" * 36]),
    # Indian names (2026-10-30): in a sentence, a list, bare UI labels, titles, paths, greetings
    ("Please call Tanmay about the invoice tomorrow.", ["Tanmay"]),
    ("Akash sent the report.", ["Akash"]),
    ("Ask Priyanshu Sharma for the keys.", ["Priyanshu"]),
    ("Yash and Harsh will join the call.", ["Yash", "Harsh"]),
    ("Contact: Akash Gupta, Priyanshu Mehta, Yash Verma, Harsh Patel.", ["Akash", "Priyanshu", "Yash", "Harsh"]),
    ("Tanmay", ["Tanmay"]),
    ("Harsh Patel", ["Harsh"]),
    ("Priyanshu", ["Priyanshu"]),
    ("Hi, Akash", ["Akash"]),
    ("Inbox - Yash Verma - Outlook", ["Yash"]),
    (r"C:\Users\tanmay\Documents\notes.txt", ["tanmay"]),
    ("Assigned to: Harsh", ["Harsh"]),
]
# Envelopes whose free-text fields carry PII next to structural keys.
TP_ENVELOPES = [
    (ok({"window": {"title": "Inbox - priya.raman@example.com - Outlook", "class": "rctrl_renwnd32"},
         "code": CODE}), ["priya.raman@example.com", CODE]),
]


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def main() -> int:
    r = Redactor()
    fp_hits = 0
    for t in FP_TEXT:
        out = r.redact(t)
        bad = out != t
        fp_hits += bad
        print(("FP  " if bad else "ok  ") + repr(t) + ("  ->  " + repr(out) if bad else ""))
    for env in FP_ENVELOPES:
        before = copy.deepcopy(env)
        after = redact_result(copy.deepcopy(env), r)
        diffs = [(a, b) for a, b in zip(_strings(before), _strings(after)) if a != b]
        fp_hits += len(diffs)
        for a, b in diffs:
            print(f"FP  envelope {a!r}  ->  {b!r}")
        if not diffs:
            print("ok  envelope", list(before["data"] or before["error"]))
    tp_miss = 0
    for text, secrets in TP:
        out = r.redact(text)
        leaked = [s for s in secrets if s in out]
        tp_miss += bool(leaked)
        print(("MISS" if leaked else "ok  ") + f" {text!r} -> {out!r}")
    for env, secrets in TP_ENVELOPES:
        out = str(redact_result(copy.deepcopy(env), r))
        leaked = [s for s in secrets if s in out]
        tp_miss += bool(leaked)
        print(("MISS" if leaked else "ok  ") + f" envelope -> {out}")
    print(f"\nfalse positives: {fp_hits} | true-positive misses: {tp_miss}/{len(TP) + len(TP_ENVELOPES)}")
    return 1 if fp_hits or tp_miss else 0


if __name__ == "__main__":
    sys.exit(main())
