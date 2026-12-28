"""Guardrails: actions that send, buy, post, delete or confirm wait for the user's approval (user decision 2026-11-03).

The surfaces ask `*_reason(...)` before acting; a non-None reason means: do not act, create an `approve` user task whose
handler performs exactly this action with guarded=False (mcp/guarded.py, core/usertasks), and tell the agent. The agent cannot approve: only the user's
click in the Chopper app runs the action. Deterministic rules from GuardSettings, no model involved.
"""
from __future__ import annotations

import re
from typing import Any

from .settings import guard_settings

_DESKTOP_REFS: dict[tuple[str, int, str], str] = {}  # (session, hwnd, ref) -> last label of its path, from find_elements
_LABEL = re.compile(r'(?P<type>[A-Za-z]+) "(?P<name>.*)"$')


def active() -> bool:
    return guard_settings().enabled


EXTRA_WORDS: set[str] = set()  # added by an opened task pack (packs/engine.py); only ever tightens the guard


def risky_word(name: str | None) -> str | None:
    text = " ".join((name or "").split()).casefold()
    if text in guard_settings().safe_names:
        return None
    for word in (*guard_settings().risky_words, *sorted(EXTRA_WORDS)):
        if re.search(r"(?<!\w)" + re.escape(word.casefold()) + r"(?!\w)", text):
            return word
    return None


# -- browser ------------------------------------------------------------------------

# element facts read in the page before acting: is it a submit control, is it a field inside a form, a search box
ELEMENT_INFO_JS = """e => {
  const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || '').toLowerCase();
  const submit = (tag === 'button' && !!e.form && (type === '' || type === 'submit'))
              || (tag === 'input' && (type === 'submit' || type === 'image'));
  const search = type === 'search' || e.getAttribute('role') === 'searchbox' || !!e.closest('[role=search]');
  return {tag, type, submit, in_form: !!e.form, search};
}"""


def browser_click_reason(role: str, name: str, info: dict[str, Any]) -> str | None:
    if not active():
        return None
    if info.get("submit"):
        return f"clicking {role} '{name}' submits a form"
    if word := risky_word(name):
        return f"clicking {role} '{name}' looks like it sends or commits something ('{word}')"
    return None


def browser_enter_reason(role: str, name: str, info: dict[str, Any]) -> str | None:
    """Enter (browser_type submit=true, or browser_press_key Enter) in a field; search boxes are let through."""
    if not active() or info.get("search") or role == "searchbox":
        return None
    return f"pressing Enter in {role} '{name}' submits what was typed"


# -- desktop ------------------------------------------------------------------------

def remember_desktop(session_id: str, hwnd: int, result: dict[str, Any]) -> None:
    """Called with every desktop find_elements result: the guard needs each ref's control type and name."""
    for res in (result.get("data") or {}).get("results") or []:
        for m in res.get("matches") or []:
            _DESKTOP_REFS[(session_id, hwnd, m["ref"])] = (m.get("path") or "").rsplit(" > ", 1)[-1]


def desktop_reason(action: str, session_id: str, hwnd: int, query: dict[str, Any] | None) -> str | None:
    """invoke/click/toggle on a Button, MenuItem or Hyperlink whose name has a risky word."""
    if not active() or not query:
        return None
    label = _DESKTOP_REFS.get((session_id, hwnd, str(query.get("ref"))), "") if "ref" in query else ""
    m = _LABEL.match(label)
    ctype, name = (m["type"], m["name"]) if m else (query.get("control_type", ""), query.get("name", ""))
    # shortcut: a query by automation_id alone, or a ref never seen in find_elements, is not checked
    if ctype and ctype not in ("Button", "MenuItem", "Hyperlink", "SplitButton"):
        return None
    if word := risky_word(name):
        return f"{action} on {ctype or 'control'} '{name}' looks like it sends or commits something ('{word}')"
    return None


if __name__ == "__main__":
    assert risky_word("Submit order") == "submit" and risky_word("Place order") in ("order", "place order")
    assert risky_word("Submarine") is None and risky_word("Easy Apply") is None and risky_word("Next") is None
    assert risky_word("Submit application") == "submit" and risky_word("Apply to Acme") == "apply"
    remember_desktop("s", 1, {"data": {"results": [{"matches": [{"ref": "0.4", "path": 'Window "X" > Button "Submit order"'},
                                                                {"ref": "0.5", "path": 'Window "X" > Edit "Customer name"'}]}]}})
    assert desktop_reason("invoke", "s", 1, {"ref": "0.4"}) and desktop_reason("invoke", "s", 1, {"ref": "0.5"}) is None
    assert browser_enter_reason("textbox", "q", {"search": True}) is None and browser_enter_reason("textbox", "Message", {})
    print("guard self-check: PASS")
