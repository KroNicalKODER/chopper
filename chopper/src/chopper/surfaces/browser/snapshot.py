"""Playwright AI aria snapshot -> discovery Nodes (TreeSource for the shared engine).

Line form (Playwright 1.64, aria_snapshot(mode="ai", boxes=True)):
  - role "name" [attr] [ref=e8] [box=x,y,w,h]: inline text
  - /url: https://...        (property of the parent line)
Refs are Playwright's own (e8, f1e3) and act through `aria-ref=<ref>` locators.
Lines without a ref get a synthetic dotted ref and no actions.
"""
from __future__ import annotations

import json
import re
from typing import Iterator

from ...core.discovery import Node
from ...core.settings import discovery_settings

_LINE = re.compile(r"^(?P<indent>\s*)- (?P<body>.*)$")
_HEAD = re.compile(r'^(?P<role>[^\s":\[]+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?(?P<rest>.*)$')
_ATTR = re.compile(r"\[([^\]=]+)(?:=([^\]]*))?\]")
_CLICK = {"button", "link", "checkbox", "radio", "menuitem", "menuitemcheckbox", "menuitemradio", "tab",
          "option", "switch", "treeitem", "combobox"}
_TYPE = {"textbox", "searchbox", "combobox", "spinbutton", "slider"}
_FIELDS = _TYPE | {"checkbox", "radio", "switch", "listbox"}
ROOT = "0"


def _actions(role: str, attrs: dict[str, str]) -> list[str]:
    if "disabled" in attrs or "ref" not in attrs:
        return []
    acts = []
    if role in _CLICK or attrs.get("cursor") == "pointer":
        acts.append("click")
    if role in _TYPE:
        acts.append("type")
    return acts


def _split_rest(rest: str) -> tuple[dict[str, str], str]:
    attrs, pos = {}, 0
    rest = rest.strip()
    while True:
        m = _ATTR.match(rest, pos)
        if not m:
            break
        attrs[m.group(1).strip()] = (m.group(2) or "").strip()
        pos = m.end()
        while pos < len(rest) and rest[pos] == " ":
            pos += 1
    tail = rest[pos:].strip()
    text = tail[1:].strip() if tail.startswith(":") else ""
    return attrs, text.strip('"')


def _rect(box: str | None) -> list[int] | None:
    try:
        x, y, w, h = (int(float(v)) for v in (box or "").split(","))
    except ValueError:
        return None
    return [x, y, x + w, y + h] if w > 0 and h > 0 else None


def _label_text(nodes: list[Node], by_ref: dict[str, Node]) -> str:
    """The last words in this stretch of the page; the words on buttons and links are no label."""
    for n in reversed(nodes):
        parent = by_ref.get(n.parent or "")
        if (n.role not in _CLICK | _FIELDS | {"img"} and not (parent and parent.role in _CLICK)
                and any(c.isalnum() for c in n.name)):
            return n.name if len(n.name) <= discovery_settings().label_beside_max_chars else ""
    return ""


def _label_beside(nodes: list[Node], at: int, by_ref: dict[str, Node], index: dict[str, int]) -> str:
    """The label in front of a text field the page gave no name. "" when it is not clear which words belong to it."""
    def end(i: int) -> int:
        return next((j for j in range(i + 1, len(nodes)) if nodes[j].depth <= nodes[i].depth), len(nodes))

    top = nodes[at].parent
    for _ in range(discovery_settings().label_beside_levels):
        if top is None or top == ROOT:
            return ""
        start, stop = index[top], end(index[top])
        if sum(n.role in _FIELDS for n in nodes[start:stop]) == 1:
            if text := _label_text(nodes[start + 1:at], by_ref):
                return text
            top = nodes[start].parent
            continue
        # several fields side by side: only when each has its own words right in front of it
        parts = [nodes[i:end(i)] for i in range(start + 1, stop) if nodes[i].parent == top]
        label = ""
        for before, part in zip([[], *parts], parts):
            if any(n.role in _FIELDS for n in part):
                text = "" if any(n.role in _FIELDS for n in before) else _label_text(before, by_ref)
                if not text:
                    return ""
                if nodes[at] in part:
                    label = text if sum(n.role in _FIELDS for n in part) == 1 else ""
        return label
    return ""


def _question(nodes: list[Node], at: int, index: dict[str, int]) -> str:
    """The words in front of a nameless group of choices ("Are you over 18?" before Yes / No), nothing to press in between."""
    for _ in range(discovery_settings().label_beside_levels):
        top = nodes[at].parent
        if top is None or top == ROOT:
            return ""
        for n in reversed(nodes[index[top] + 1:at]):
            if n.role in _CLICK | _FIELDS:
                return ""
            if any(c.isalnum() for c in n.name):
                return n.name
        at = index[top]
    return ""


def _name_groups(nodes: list[Node]) -> None:
    index = {n.ref: i for i, n in enumerate(nodes)}
    for i, n in enumerate(nodes):
        if n.role in ("group", "radiogroup") and not n.name:
            n.name = _question(nodes, i, index)


def _name_fields(nodes: list[Node], unnamed: list[int]) -> None:
    """Page order. Two fields with the same words keep no name: the words do not tell them apart."""
    by_ref, index = {n.ref: n for n in nodes}, {n.ref: i for i, n in enumerate(nodes)}
    labels = {i: _label_beside(nodes, i, by_ref, index) for i in unnamed}
    for i, text in labels.items():
        if text and list(labels.values()).count(text) == 1:
            nodes[i].name = text


def _inner_words(nodes: list[Node]) -> None:
    """Page order. A title with a highlighted search word: neither the heading nor its link has a name, only the pieces inside do."""
    cap = discovery_settings().label_raw_chars
    for i, n in enumerate(nodes):
        if n.name or n.role not in ("heading", "link", "button", "option", "tab", "menuitem"):
            continue
        parts, covered = [], None  # covered: inside a named element, whose name already says it
        for m in nodes[i + 1:]:
            if m.depth <= n.depth or sum(map(len, parts)) > cap:
                break
            if covered is not None and m.depth > covered:
                continue
            covered = m.depth if m.name else None
            if m.name and m.role != "img":
                parts.append(m.name)
        n.words = " ".join(parts)[:cap]


def parse(snapshot: str, title: str = "", viewport_h: int | None = None) -> list[Node]:
    """Returns nodes breadth-first (parents before children)."""
    root = Node(ROOT, None, 0, title, "document", "document")
    nodes = [root]
    stack: list[tuple[int, Node]] = [(-1, root)]
    counts: dict[str, int] = {}
    pointer: dict[str, bool] = {}
    linked: dict[str, bool] = {}
    unnamed: list[int] = []
    for line in snapshot.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        indent, body = len(m.group("indent")), m.group("body")
        while stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        if body.startswith("/"):  # property line, e.g. /url: ...
            key, _, val = body[1:].partition(":")
            if key == "url" and not parent.automation_id:
                parent.automation_id = val.strip()
            continue
        h = _HEAD.match(body)
        if not h:
            continue
        role = h.group("role")
        try:
            name = json.loads(f'"{h.group("name")}"') if h.group("name") is not None else ""
        except ValueError:
            name = h.group("name") or ""
        attrs, text = _split_rest(h.group("rest"))
        if role == "text" and not attrs and body.startswith("text:"):
            text = body[5:].strip().strip('"')
        k = counts[parent.ref] = counts.get(parent.ref, -1) + 1
        rect = _rect(attrs.get("box"))
        offscreen = bool(rect and viewport_h and (rect[3] <= 0 or rect[1] >= viewport_h))
        inside = pointer.get(parent.ref, False)  # a list of suggestions: the hand is on the list, the words are its lines
        acts = _actions(role, attrs)
        if inside and not acts and "ref" in attrs and (name or text):
            acts = ["click"]
        in_link = parent.role == "link" and bool(parent.actions) or linked.get(parent.ref, False)
        if in_link and not acts and "ref" in attrs and (name or text) and "disabled" not in attrs:
            acts = ["click"]  # a product's name inside its link: often the only words that are found
        node = Node(attrs.get("ref") or f"{parent.ref}.{k}", parent.ref, parent.depth + 1, name or text,
                    role, role, attrs.get("placeholder", ""), rect, offscreen, acts)
        linked[node.ref] = in_link and role not in _CLICK | _FIELDS
        pointer[node.ref] = role not in _CLICK | _FIELDS and (inside or attrs.get("cursor") == "pointer")
        if role in _TYPE and not name:
            unnamed.append(len(nodes))
        nodes.append(node)
        stack.append((indent, node))
    _name_fields(nodes, unnamed)
    _name_groups(nodes)
    _inner_words(nodes)
    nodes.sort(key=lambda n: n.depth)  # stable: DFS order within a level -> BFS
    return nodes


class SnapshotSource:
    whole = True

    def __init__(self, snapshot: str, title: str = "", viewport_h: int | None = None, key: str = "browser:main") -> None:
        self.key = key  # one discovery graph per browser window
        self._nodes = parse(snapshot, title, viewport_h)

    def iter_nodes(self) -> Iterator[Node]:
        yield from self._nodes


if __name__ == "__main__":
    sample = """- generic [ref=e3] [box=0,155,1280,285]:
  - link "About \\"DDG\\"" [ref=e5] [cursor=pointer] [box=538,155,205,200]:
    - /url: //duckduckgo.com/about.html
  - generic [ref=e7] [box=357,385,567,40]:
    - textbox [active] [ref=e8] [box=368,385,461,40]
    - button "Submit" [ref=e9] [cursor=pointer] [box=874,385,49,40]
  - paragraph [ref=e10]: Some inline text
  - text: loose text"""
    ns = {n.ref: n for n in parse(sample, "DDG", 720)}
    assert ns["e5"].name == 'About "DDG"' and ns["e5"].automation_id == "//duckduckgo.com/about.html"
    assert ns["e8"].actions == ["type"] and ns["e8"].parent == "e7" and ns["e8"].depth == 3
    assert ns["e9"].actions == ["click"] and ns["e9"].rect == [874, 385, 923, 425]
    assert ns["e10"].name == "Some inline text" and ns["e10"].actions == []
    assert ns["e3.3"].name == "loose text" and ns["e3.3"].role == "text"
    assert [n.depth for n in parse(sample)] == sorted(n.depth for n in parse(sample))
    def names(text: str) -> list[str]:
        return [n.name for n in parse("- generic [ref=e1]:\n" + text) if n.role == "textbox"]
    wrapped = """  - generic [ref=e2]:
    - text: First Name
    - textbox [ref=e3]: Asha
  - generic [ref=e4]:
    - text: Email
    - textbox [ref=e5]"""
    assert names(wrapped) == ["First Name", "Email"]
    assert names("  - text: City\n  - textbox [ref=e2]\n  - text: Phone\n  - textbox [ref=e3]") == ["City", "Phone"]
    assert names("  - textbox [ref=e2]\n  - text: City\n  - textbox [ref=e3]\n  - text: Phone") == ["", ""]  # words behind
    assert names(wrapped.replace("Email", "First Name")) == ["Asha", ""]  # the same words twice tell nothing
    assert names('  - text: City\n  - textbox "Town" [ref=e2]') == ["Town"]  # the page's own name wins
    assert names('  - button "Help" [ref=e2]:\n    - text: Help\n  - textbox [ref=e3]') == [""]
    asked = """- generic [ref=e1]:
  - generic [ref=e2]:
    - generic [ref=e3]: Allowed to work?
    - group [ref=e4]:
      - button "Yes" [ref=e5]
  - generic [ref=e6]:
    - group [ref=e7]:
      - button "Yes" [ref=e8]"""
    assert [n.name for n in parse(asked) if n.role == "group"] == ["Allowed to work?", ""]  # nothing of its own: no guess
    listed = {n.name: n.actions for n in parse("""- generic [ref=e1] [cursor=pointer]:
  - generic [ref=e2]: Lisbon, PRT
- button "Save" [ref=e3] [cursor=pointer]:
  - generic [ref=e4]: Now""")}
    assert listed["Lisbon, PRT"] == ["click"] and listed["Now"] == []
    shop = {n.name: n.actions for n in parse("""- link "Acme Derby Shoes Rs. 99" [ref=e1] [cursor=pointer]:
  - generic [ref=e2]:
    - heading "Derby Shoes" [level=4] [ref=e3]
    - button "Wishlist" [disabled] [ref=e4]""")}
    assert shop["Derby Shoes"] == ["click"] and shop["Wishlist"] == []
    hit = {n.ref: n for n in parse("""- heading [level=3] [ref=e1]:
  - link [ref=e2] [cursor=pointer]:
    - generic [ref=e3]:
      - text: rotor/
      - emphasis [ref=e4]: Heli
      - text: "-Game" """)}
    assert hit["e1"].words == hit["e2"].words == "rotor/ Heli -Game" and not hit["e2"].name
    print("snapshot self-check: PASS")
