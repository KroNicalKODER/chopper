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

_LINE = re.compile(r"^(?P<indent>\s*)- (?P<body>.*)$")
_HEAD = re.compile(r'^(?P<role>[^\s":\[]+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?(?P<rest>.*)$')
_ATTR = re.compile(r"\[([^\]=]+)(?:=([^\]]*))?\]")
_CLICK = {"button", "link", "checkbox", "radio", "menuitem", "menuitemcheckbox", "menuitemradio", "tab",
          "option", "switch", "treeitem", "combobox"}
_TYPE = {"textbox", "searchbox", "combobox", "spinbutton"}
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


def parse(snapshot: str, title: str = "", viewport_h: int | None = None) -> list[Node]:
    """Returns nodes breadth-first (parents before children)."""
    root = Node(ROOT, None, 0, title, "document", "document")
    nodes = [root]
    stack: list[tuple[int, Node]] = [(-1, root)]
    counts: dict[str, int] = {}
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
        node = Node(attrs.get("ref") or f"{parent.ref}.{k}", parent.ref, parent.depth + 1, name or text,
                    role, role, attrs.get("placeholder", ""), rect, offscreen, _actions(role, attrs))
        nodes.append(node)
        stack.append((indent, node))
    nodes.sort(key=lambda n: n.depth)  # stable: DFS order within a level -> BFS
    return nodes


class SnapshotSource:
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
    print("snapshot self-check: PASS")
