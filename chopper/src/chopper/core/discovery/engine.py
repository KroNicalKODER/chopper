"""Surface-agnostic element discovery: graph, scoring, paging, near, fingerprint, outline.

The raw tree stays in the process that owns the TreeSource; only top matches leave,
and the MCP boundary redacts them. Moved unchanged from the desktop worker.
"""
from __future__ import annotations

import difflib
import hashlib
import re
import time
from typing import Any

from ..errors import ChopperError
from ..settings import discovery_settings
from .contract import TreeSource
from .model import Graph, Node

PERFECT = 100
_NEAR_PENALTY = {"sibling": 0, "child": 0, "parent": 40, "near": 20}

# Last graph / fingerprint per source key (no live handles; refs are re-resolved by the surface).
GRAPHS: dict[str, Graph] = {}
FINGERPRINTS: dict[str, str] = {}


def known(key: str, ref: str) -> Node | None:
    return GRAPHS.get(key, {}).get(ref)


def build(source: TreeSource, keywords: list[str] | None = None, early_stop: bool = False) -> tuple[Graph, bool]:
    """Consume the source BFS into a graph. With keywords + early_stop, stop once every
    keyword has find_perfect_stop perfect matches. Returns (graph, complete)."""
    cfg = discovery_settings()
    graph: Graph = {}
    perfect = {k: 0 for k in keywords or []}
    deadline = time.monotonic() + cfg.find_timeout_s
    complete = True
    for node in source.iter_nodes():
        if node.parent is not None:
            parent = graph.get(node.parent)
            if parent is None:
                continue
            parent.children.append(node.ref)
        graph[node.ref] = node
        for kw in perfect:
            if is_perfect(node, kw):
                perfect[kw] += 1
        if len(graph) >= cfg.find_max_nodes or time.monotonic() > deadline:
            complete = False
            break
        if early_stop and perfect and all(n >= cfg.find_perfect_stop for n in perfect.values()):
            complete = False
            break
    GRAPHS[source.key] = graph
    return graph, complete


def _label(node: Node) -> str:
    """Full name: the MCP boundary redacts first and then shortens (shorten_labels)."""
    name = node.name.replace("\n", " ")[:discovery_settings().label_raw_chars]
    return f'{node.role} "{name}"' if name else node.role


# shortcut: a name containing '" > ' or '" [' ends early here; escape names in labels if that shows up
_LABEL_NAME = re.compile(r'"(.*?)"(?=$| > | \[)')
_PLACEHOLDER = re.compile(r"\{\{[A-Z_]+_\d+\}\}")


def shorten_labels(text: str) -> str:
    """Cut every label name to label_chars, never inside a placeholder. Call on redacted text only."""
    n = discovery_settings().label_chars

    def cut(m: re.Match) -> str:
        name = m.group(1)
        end = next((p.end() for p in _PLACEHOLDER.finditer(name) if p.start() < n < p.end()), n)
        return f'"{name[:end]}"'
    return _LABEL_NAME.sub(cut, text)


def path_of(graph: Graph, ref: str) -> str:
    labels, cur = [], ref
    while cur is not None:
        node = graph[cur]
        labels.append(_label(node))
        cur = node.parent
    labels.reverse()
    tail = discovery_settings().find_path_tail
    if len(labels) > tail + 1:
        labels = [labels[0], "..."] + labels[-tail:]
    return " > ".join(labels)


def nth_of(graph: Graph, ref: str) -> str | None:
    """"2 of 3" when several elements one can act on show the same path; page order, whatever is scrolled into view."""
    node, path = graph[ref], shorten_labels(path_of(graph, ref))
    label = shorten_labels(_label(node))
    twins = [r for r, n in graph.items() if n.role == node.role and n.actions and shorten_labels(_label(n)) == label
             and shorten_labels(path_of(graph, r)) == path] if node.actions and (node.name or "type" not in node.actions) else []  # nameless text fields: the place alone proves nothing
    return f"{twins.index(ref) + 1} of {len(twins)}" if len(twins) > 1 else None


def score(node: Node, keyword: str) -> float:
    kw = keyword.strip().casefold()
    name = node.name.strip().casefold()
    aid = node.automation_id.casefold()
    if not kw:
        return 0.0
    if name == kw:
        base = PERFECT
    elif aid == kw:
        base = 90
    elif name.startswith(kw):
        base = 80
    elif re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", name):
        base = 70
    elif kw in name:
        base = 60
    elif kw in aid:
        base = 40
    elif kw == node.role.casefold():  # control type weighs lightly; finds unnamed fields
        base = 30
    else:
        ratio = difflib.SequenceMatcher(None, kw, name).ratio() if name else 0.0
        base = 50 * ratio if ratio >= 0.8 else 0.0
    if node.words and base <= 30:  # spaces do not count: a highlighted word comes in pieces ("rotor/" "Heli" "-Game")
        whole, part = "".join(node.words.casefold().split()), "".join(kw.split())
        base = max(base, 95 if whole == part else 78 if whole.startswith(part) else 60 if part in whole else 0)
    if not base:
        return 0.0
    bonus = (5 if node.actions else 0) + (3 if not node.offscreen else 0)
    return base + bonus - min(node.depth, 30) * 0.1


def is_perfect(node: Node, keyword: str) -> bool:
    return node.name.strip().casefold() == keyword.strip().casefold() and bool(node.actions)


def _public(graph: Graph, ref: str, s: int | None = None, whole: bool = False) -> dict[str, Any]:
    node = graph[ref]
    out: dict[str, Any] = {"ref": ref, "path": path_of(graph, ref), "actions": node.actions}
    if s is not None:
        out["score"] = s
        if node.words:
            out["text"] = node.words
    if node.offscreen:
        out["offscreen"] = True
    up = node  # loose words on a web link or button cannot be acted on themselves: say what to press
    while not node.actions and up.parent and (up := graph.get(up.parent)):
        if up.role in ("link", "button", "tab", "menuitem"):
            if "click" in up.actions:
                out["press"] = up.ref
            break
    if not node.actions and "press" not in out:  # a heading around its link: the link is listed without a name of its own
        inner = [c for c in node.children if c in graph and graph[c].role == "link" and "click" in graph[c].actions]
        if len(inner) == 1 and not graph[inner[0]].name:
            out["press"] = inner[0]
    if whole and (nth := nth_of(graph, ref)):
        out["nth"] = nth
    return out


def find(source: TreeSource, keywords: list[str], page: int = 1) -> dict[str, Any]:
    size = discovery_settings().find_page_size
    graph, complete = build(source, keywords, early_stop=page == 1 and not source.whole)
    start = (page - 1) * size
    results, more = [], []
    for kw in keywords:
        ranked = sorted(((score(n, kw), ref) for ref, n in graph.items()), key=lambda t: -t[0])
        ranked = [(s, ref) for s, ref in ranked if s > 0]
        chunk = ranked[start:start + size]
        if len(ranked) > start + size or (not complete and chunk):
            more.append(kw)
        if not chunk:
            continue  # no match: omit, costs no tokens
        results.append({"keyword": kw, "matches": [_public(graph, ref, round(s), source.whole) for s, ref in chunk]})
    return {"results": results, "more": more, "page": page,
            "searched_nodes": len(graph), "complete": complete}


def _gap(a: list[int], b: list[int]) -> float:
    dx = max(b[0] - a[2], a[0] - b[2], 0)
    dy = max(b[1] - a[3], a[1] - b[3], 0)
    return (dx * dx + dy * dy) ** 0.5


def _direction(a: list[int], b: list[int]) -> str:
    ax, ay = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    bx, by = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    dx, dy = bx - ax, by - ay
    if abs(dx) >= abs(dy):
        return "right" if dx > 0 else "left"
    return "below" if dy > 0 else "above"


def same_identity(a: Node, b: Node) -> bool:
    return (a.name, a.role_key) == (b.name, b.role_key)


def near(source: TreeSource, ref: str, keywords: list[str] | None = None, control_type: str | None = None,
         limit: int | None = None, code: str = "UIA") -> dict[str, Any]:
    limit = discovery_settings().find_near_limit if limit is None else limit
    old = known(source.key, ref)
    graph, _complete = build(source)
    target = graph.get(ref)
    if target is None or (old and not same_identity(old, target)):
        raise ChopperError(code, "ref is stale or unknown; call find_elements again", ref=ref)
    ancestors, cur = set(), target.parent
    while cur is not None:
        ancestors.add(cur)
        cur = graph[cur].parent
    ranked = []
    for r, node in graph.items():
        if r == ref or (r in ancestors and r != target.parent) or not node.rect or not target.rect:
            continue
        if control_type and node.role != control_type:
            continue
        if keywords and not any(score(node, kw) > 0 for kw in keywords):
            continue
        if not (node.name or node.actions):
            continue
        relation = ("sibling" if node.parent == target.parent else "child" if node.parent == ref
                    else "parent" if r == target.parent else "near")
        ranked.append((_gap(target.rect, node.rect) + _NEAR_PENALTY[relation], r, relation))
    ranked.sort()
    items = [{**_public(graph, r, whole=source.whole), "relation": rel, "direction": _direction(target.rect, graph[r].rect),
              "gap_px": round(g - _NEAR_PENALTY[rel])}
             for g, r, rel in ranked[:max(1, min(limit, 20))]]
    return {"target": _public(graph, ref, whole=source.whole), "near": items}


def fingerprint(graph: Graph) -> str:
    digest = hashlib.sha1()
    for ref in sorted(graph):
        n = graph[ref]
        digest.update(f"{ref}|{n.role_key}|{n.name}|{n.automation_id}\n".encode("utf-8", "replace"))
    return digest.hexdigest()


def tree_summary(source: TreeSource, debug: bool = False, start_ref: str = "0", depth: int = 3,
                 max_nodes: int = 60, code: str = "UIA") -> dict[str, Any]:
    cfg = discovery_settings()
    graph, complete = build(source)
    fp = fingerprint(graph)
    prev = FINGERPRINTS.get(source.key)
    FINGERPRINTS[source.key] = fp
    out: dict[str, Any] = {"node_count": len(graph), "changed": None if prev is None else prev != fp,
                           "complete": complete}
    if debug:
        if start_ref not in graph:
            raise ChopperError(code, "start_ref not in the current tree", ref=start_ref)
        depth = max(0, min(int(depth), cfg.tree_outline_max_depth))
        max_nodes = max(1, min(int(max_nodes), cfg.tree_outline_max_nodes))
        lines, stack = [], [(start_ref, 0)]
        while stack and len(lines) < max_nodes:
            ref, d = stack.pop()
            n = graph[ref]
            acts = f' [{",".join(n.actions)}]' if n.actions else ""
            lines.append(f'{"  " * d}{ref} {_label(n)}{acts}')
            if d < depth:
                stack.extend((c, d + 1) for c in reversed(n.children))
        out["outline"] = lines
        out["outline_truncated"] = bool(stack)
    return out
