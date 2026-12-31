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
ELEMENT_INFO_JS = r"""e => {
  const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || '').toLowerCase();
  const submit = (tag === 'button' && !!e.form && (type === '' || type === 'submit'))
              || (tag === 'input' && (type === 'submit' || type === 'image'));
  // a form that only asks for a page (GET) and holds no password or longer text; its own button says what it is for
  const f = e.form, by = submit ? e : f && [...f.elements].find(b => b.type === 'submit' || b.type === 'image');
  const get = !!f && (by?.getAttribute('formmethod') || f.getAttribute('method') || 'get').toLowerCase() === 'get'
              && !f.querySelector('input[type=password],input[type=file],textarea');
  // shops often build it as a plain text box: named q or search, or labelled "Search ...", in no form or in one that only asks for a page
  const plain = b => b?.tagName === 'INPUT' && ['', 'text'].includes((b.getAttribute('type') || '').toLowerCase())
                     && (/^(q|query|keywords?|search.*)$/i.test(b.name || b.id) || /^search\b/i.test(b.getAttribute('aria-label') || b.placeholder || b.title));
  const search = submit ? get && plain([...f.elements].find(b => b.tagName === 'INPUT' && !['hidden', 'submit', 'image'].includes(b.type)))
                        : type === 'search' || e.getAttribute('role') === 'searchbox' || !!e.closest('[role=search]') || (get || !f) && plain(e);
  const button = get && by ? (by.getAttribute('aria-label') || by.innerText || by.value || '').trim() : '';
  const href = /^https?:/.test(e.closest('a[href]')?.href || '');
  return {tag, type, submit, href, in_form: !!f, search, button};
}"""


# What pressing this element really presses: the button or link around it, also across shadow roots, and every name a person could read on it.
PRESS_JS = r"""e => {
  const up = n => n.assignedSlot || n.parentElement || (n.getRootNode() instanceof ShadowRoot ? n.getRootNode().host : null);
  let p = e;
  while (p && !p.matches('a[href],button,input,select,textarea,summary,' + ['button', 'link', 'menuitem', 'tab', 'option', 'checkbox', 'radio', 'switch'].map(r => `[role=${r}]`).join())) p = up(p);
  const real = !!p, own = !p || p === e;
  p = p || e;
  const tag = p.tagName.toLowerCase(), knob = tag === 'input' && ['submit', 'button', 'reset', 'image'].includes(p.type);
  const names = [p.getAttribute('aria-label'), ...(p.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map(i => p.getRootNode().getElementById?.(i)?.textContent),
                 tag === 'input' || tag === 'select' || tag === 'textarea' ? '' : p.innerText ?? p.textContent, knob ? p.value : '',
                 ...[...p.querySelectorAll('slot')].flatMap(s => s.assignedNodes()).map(n => n.innerText ?? n.textContent)];
  if (!names.some(n => /\p{L}/u.test(n || '')))
    names.push(p.title, p.getAttribute('alt'), ...[...p.querySelectorAll('img[alt],[title],[aria-label],svg title')].map(n => n.getAttribute('alt') || n.getAttribute('title') || n.getAttribute('aria-label') || n.textContent));
  const text = !knob && ['input', 'textarea', 'select'].includes(tag) || e.isContentEditable;
  return {...(""" + ELEMENT_INFO_JS + r""")(p), real, own, text, role: p.getAttribute('role') || (tag === 'a' ? 'link' : knob ? 'button' : tag),
          names: names.map(n => (n || '').replace(/\s+/g, ' ').trim().slice(0, 400)).filter(Boolean)};
}"""


# a click on one of these only opens or focuses it; its name is the form's question ("... post-employment restrictions?")
_FIELDS = ("combobox", "textbox", "searchbox", "spinbutton", "listbox", "slider")


# a colour or size to choose, even when the page builds it as a submit button; what it sends by itself the network backstop holds
_CHOICES = ("radio", "tab")


def _looks_up(info: dict[str, Any]) -> bool:
    """A search: a GET form whose button says Search or Find. If its page sends something else instead, the network backstop holds that."""
    return " ".join((info.get("button") or "").split()).casefold() in guard_settings().search_names


def browser_click_reason(role: str, name: str, info: dict[str, Any]) -> str | None:
    if not active() or info.get("submit") and (_looks_up(info) or info.get("search")):
        return None
    if info.get("submit") and role not in _CHOICES:
        return f"clicking {role} '{name}' submits a form"
    if role in _FIELDS or role == "link" and info.get("href") and len(name.split()) > guard_settings().link_words:
        return None
    if word := risky_word(name):
        return f"clicking {role} '{name}' looks like it sends or commits something ('{word}')"
    return None


def press_reason(role: str, name: str, info: dict[str, Any]) -> str | None:
    """The one rule for every way to press something (click, tick, Enter, Space). info: PRESS_JS of the element."""
    role = role if info["own"] else info["role"]
    words = [n for n in info["names"] if info["real"] or len(n.split()) <= guard_settings().link_words]  # a whole card of text is no button
    return next((r for n in dict.fromkeys((name, *words)) if (r := browser_click_reason(role, n, info))), None)


def key_reason(key: str, info: dict[str, Any] | None) -> str | None:
    """A key on the focused element: Enter in a field sends it; Enter or Space on anything else presses it."""
    key = key.rsplit("+", 1)[-1]
    if not active() or not info or info["tag"] in ("body", "html") or key not in ("Enter", "NumpadEnter", "Space"):
        return None
    name = (info["names"] or [""])[0]
    if info["text"] and not (key == "Space" and info["type"] in ("checkbox", "radio")):
        return None if key == "Space" else browser_enter_reason(info["role"], name, info)
    return None if key == "Space" and info["tag"] == "a" and info["role"] == "link" else press_reason(info["role"], name, info)


# only words of consent: an option is often a plain fact ("Post-graduate", "Strongly agree")
_CONSENT = re.compile(r"\b(i|we)( hereby)? (agree|accept|consent)\b|^accept(ed)?$", re.I)


def browser_select_reason(name: str, option: str) -> str | None:
    if active() and _CONSENT.search(" ".join(option.split())):
        return f"choosing '{option}' in '{name}' agrees to something in your name"
    return None


def browser_enter_reason(role: str, name: str, info: dict[str, Any]) -> str | None:
    """Enter (browser_type submit=true, or browser_press_key Enter) in a field; search boxes are let through."""
    if not active() or info.get("search") or role == "searchbox" or _looks_up(info):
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
    q = "Are you subject to any post-employment restrictions?"
    assert browser_click_reason("combobox", q, {}) is None and browser_click_reason("button", "Post", {}) and browser_click_reason("combobox", q, {"submit": True})
    assert browser_enter_reason("textbox", "q", {"search": True}) is None and browser_enter_reason("textbox", "Message", {})
    assert browser_click_reason("button", "Search", {"submit": True, "button": " Search "}) is None and browser_enter_reason("textbox", "Find", {"button": "Find"}) is None
    assert browser_click_reason("button", "Search", {"submit": True, "button": ""}) and browser_click_reason("button", "Subscribe", {"submit": True, "button": "Subscribe"})
    box = "Mixer 750 W Add to Compare 4.3 53,670 Ratings 3 Jars 31% off Buy 2 items, save extra 5%"
    assert browser_click_reason("link", box, {"href": True}) is None and browser_click_reason("link", box, {}) and browser_click_reason("button", box, {"href": True})
    assert browser_click_reason("link", "Buy now", {"href": True}) and browser_click_reason("button", "Add to Cart", {"submit": True})
    assert browser_click_reason("radio", "Grey 24,349.00 In stock", {"submit": True}) is None and browser_click_reason("radio", "Buy it for me", {"submit": True})
    assert browser_select_reason("Privacy policy", "I Agree") and browser_select_reason("Terms", "Accept")
    assert not any(browser_select_reason("x", o) for o in ("Strongly agree", "Post-graduate", "I disagree", "Order desk"))
    print("guard self-check: PASS")
