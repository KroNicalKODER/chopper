from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Node:
    ref: str
    parent: str | None
    depth: int
    name: str
    role: str  # UIA control type name / ARIA role
    role_key: int | str  # identity half of the stale-ref check (UIA type id / ARIA role)
    automation_id: str = ""  # UIA AutomationId; browser: placeholder or link url
    rect: list[int] | None = None  # [left, top, right, bottom]
    offscreen: bool = False
    actions: list[str] = field(default_factory=list)
    words: str = ""  # what stands inside an element listed without a name; for finding only, never part of what it is
    virtual: bool = False
    handle: int = 0  # the control's own window (classic Windows controls); finds it again when only its place changed
    children: list[str] = field(default_factory=list)


Graph = dict[str, Node]
