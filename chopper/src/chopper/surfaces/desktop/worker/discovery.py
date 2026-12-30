"""UIA TreeSource for the shared discovery engine (core/discovery).

The raw tree stays in this worker. Refs are index paths from the window root
("0.3.1"), or "<container>~<k>" for the k-th virtualized item of an ItemContainer.
Acting on a ref re-walks it live and checks name + control type against the last
search, so a changed UI fails instead of hitting the wrong node.
"""
from __future__ import annotations

import hashlib
from collections import deque
from typing import Any, Iterator

import comtypes
import comtypes.automation
import win32gui
from pywinauto.controls.uiawrapper import UIAWrapper
from pywinauto.uia_defines import IUIA
from pywinauto.uia_element_info import UIAElementInfo

from ....core.discovery import Node, engine
from ....core.errors import ChopperError, Code
from ....core.settings import discovery_settings

_U = IUIA()
_M = _U.UIA_dll


def never_focus() -> None:
    """Hidden desktop: by default UIA focuses an element before every set value/invoke, which cannot work there and
    makes Windows wait 2 s each time."""
    _U.iuia = comtypes.CoCreateInstance(_M.CUIAutomation8().IPersist_GetClassID(), interface=_M.IUIAutomation2,
                                        clsctx=comtypes.CLSCTX_INPROC_SERVER)
    _U.iuia.AutoSetFocus = False
    _U.true_condition = _U.iuia.CreateTrueCondition()


_ACTIONS = (
    ("invoke", _M.UIA_IsInvokePatternAvailablePropertyId),
    ("toggle", _M.UIA_IsTogglePatternAvailablePropertyId),
    ("select", _M.UIA_IsSelectionItemPatternAvailablePropertyId),
    ("expand", _M.UIA_IsExpandCollapsePatternAvailablePropertyId),
    ("value", _M.UIA_IsValuePatternAvailablePropertyId),
)
_PROPS = [_M.UIA_NamePropertyId, _M.UIA_ControlTypePropertyId, _M.UIA_AutomationIdPropertyId,
          _M.UIA_ClassNamePropertyId, _M.UIA_NativeWindowHandlePropertyId, _M.UIA_IsOffscreenPropertyId,
          _M.UIA_BoundingRectanglePropertyId, _M.UIA_IsItemContainerPatternAvailablePropertyId] + [p for _a, p in _ACTIONS]


def _cache_request():
    req = _U.iuia.CreateCacheRequest()
    for pid in _PROPS:
        req.AddProperty(pid)
    req.TreeFilter = _U.true_condition
    return req


def _ctype(type_id: int) -> str:
    return _U.known_control_type_ids.get(type_id, str(type_id))


def _node(elem, ref: str, depth: int, parent: str | None, virtual: bool = False) -> tuple[Node, bool]:
    """Returns (node, is_item_container)."""
    if virtual:  # virtualized items are not cached; read current values
        name, type_id, aid = elem.CurrentName, elem.CurrentControlType, elem.CurrentAutomationId
        return Node(ref, parent, depth, name or "", _ctype(type_id), type_id, aid or "",
                    None, True, ["realize"], True), False
    r = elem.CachedBoundingRectangle
    rect = [r.left, r.top, r.right, r.bottom] if r.right > r.left and r.bottom > r.top else None
    type_id = elem.CachedControlType
    node = Node(ref, parent, depth, elem.CachedName or "", _ctype(type_id), type_id,
                elem.CachedAutomationId or "", rect, bool(elem.CachedIsOffscreen),
                [a for a, pid in _ACTIONS if elem.GetCachedPropertyValue(pid)],
                handle=elem.CachedNativeWindowHandle or 0)
    return node, bool(elem.GetCachedPropertyValue(_M.UIA_IsItemContainerPatternAvailablePropertyId))


def _virtual_items(elem, container_ref: str, depth: int, seen: set[tuple[str, int]]) -> Iterator[Node]:
    try:
        pat = elem.GetCurrentPattern(_M.UIA_ItemContainerPatternId).QueryInterface(
            _M.IUIAutomationItemContainerPattern)
    except Exception:
        return
    prev = comtypes.POINTER(_M.IUIAutomationElement)()
    for k in range(discovery_settings().find_virtual_cap):
        try:
            item = pat.FindItemByProperty(prev, 0, comtypes.automation.VARIANT())
        except Exception:
            return
        if not item:
            return
        prev = item
        try:
            node, _ = _node(item, f"{container_ref}~{k}", depth + 1, container_ref, virtual=True)
        except Exception:
            continue
        if (node.name, node.role_key) not in seen:  # realized items are already in the tree
            yield node


class UIASource:
    whole = False

    def __init__(self, window) -> None:
        self.window = window
        self.key = f"desktop:{int(window.handle)}"

    def iter_nodes(self) -> Iterator[Node]:
        req = _cache_request()
        root = self.window.element_info.element.BuildUpdatedCache(req)
        node, container = _node(root, "0", 0, None)
        yield node
        queue = deque([(root, node, container)])
        while queue:
            elem, parent, container = queue.popleft()
            try:
                kids = elem.FindAllBuildCache(_M.TreeScope_Children, _U.true_condition, req)
            except Exception:
                continue
            seen = set()
            for i in range(kids.Length if kids else 0):
                child = kids.GetElement(i)
                try:
                    cnode, ccont = _node(child, f"{parent.ref}.{i}", parent.depth + 1, parent.ref)
                except Exception:
                    continue
                seen.add((cnode.name, cnode.role_key))
                yield cnode
                queue.append((child, cnode, ccont))
            if container:
                yield from _virtual_items(elem, parent.ref, parent.depth, seen)


_STATE_PROPS = [_M.UIA_NamePropertyId, _M.UIA_ControlTypePropertyId, _M.UIA_ValueValuePropertyId,
                _M.UIA_ToggleToggleStatePropertyId, _M.UIA_SelectionItemIsSelectedPropertyId]


def _plain(value: Any) -> Any:
    return value if isinstance(value, (str, int, float, bool)) else None  # 'not supported' is a COM object


def state_hash(hwnds: list[int], window_of, fields_only: bool = False) -> str:
    """Unlike the discovery fingerprint this includes values, so it never leaves the controller.
    fields_only: just the elements holding a value, toggle or selection state (an approval's view, B22)."""
    req = _U.iuia.CreateCacheRequest()
    for pid in _STATE_PROPS:
        req.AddProperty(pid)
    req.TreeFilter = _U.true_condition
    digest, cap = hashlib.sha256(), discovery_settings().find_max_nodes
    for hwnd in hwnds:
        digest.update(f"#{hwnd}".encode())
        try:
            queue = deque([window_of(hwnd).element_info.element.BuildUpdatedCache(req)])
        except Exception:
            digest.update(b"unreadable")
            continue
        seen = 0
        while queue and seen < cap:
            elem, seen = queue.popleft(), seen + 1
            props = [_plain(elem.GetCachedPropertyValue(p)) for p in _STATE_PROPS]
            if not fields_only or any(v is not None for v in props[2:]):
                digest.update(repr(props).encode("utf-8", "replace"))
            try:
                kids = elem.FindAllBuildCache(_M.TreeScope_Children, _U.true_condition, req)
            except Exception:
                continue
            queue.extend(kids.GetElement(i) for i in range(kids.Length if kids else 0))
    return digest.hexdigest()


def find(window, keywords: list[str], page: int = 1) -> dict[str, Any]:
    return engine.find(UIASource(window), keywords, page)


def near(window, ref: str, keywords: list[str] | None = None, control_type: str | None = None,
         limit: int | None = None) -> dict[str, Any]:
    return engine.near(UIASource(window), ref, keywords, control_type, limit, code=Code.UIA)


def tree_summary(window, debug: bool = False, start_ref: str = "0", depth: int = 3,
                 max_nodes: int = 60) -> dict[str, Any]:
    return engine.tree_summary(UIASource(window), debug, start_ref, depth, max_nodes, code=Code.UIA)


def resolve_ref(window, ref: str):
    """Live re-walk of ref; verified against the last graph for this window."""
    known = engine.known(UIASource(window).key, ref)
    if known is None:
        raise ChopperError(Code.UIA, "unknown ref for this window; call find_elements first", ref=ref)
    try:
        return _walk_to(window, ref, known)
    except ChopperError:
        if (moved := _by_handle(window, known)) is None:
            raise
        return moved


def _by_handle(window, known: Node):
    """The control itself when only its place in the tree changed (a dialog rebuilt around it): same window handle, name, type."""
    if not known.handle or not win32gui.IsWindow(known.handle) or not win32gui.IsChild(int(window.handle), known.handle):
        return None
    try:
        elem = _U.iuia.ElementFromHandle(known.handle)
        same = (elem.CurrentName or "", elem.CurrentControlType) == (known.name, known.role_key)
    except comtypes.COMError:
        return None
    return UIAWrapper(UIAElementInfo(elem)) if same else None


def _walk_to(window, ref: str, known: Node):
    base, _, virtual = ref.partition("~")
    parts = base.split(".")
    if parts[0] != "0":
        raise ChopperError(Code.UIA, "malformed ref", ref=ref)
    req = _cache_request()  # same call as iter_nodes(), so child indexes line up
    elem = window.element_info.element.BuildUpdatedCache(req)
    for step, idx in enumerate(parts[1:], 1):
        kids = elem.FindAllBuildCache(_M.TreeScope_Children, _U.true_condition, req)
        i = int(idx)
        have = kids.Length if kids else 0
        if i >= have:
            raise ChopperError(Code.UIA, "ref is stale: the UI changed; call find_elements again",
                               ref=ref, at_step=step, index=i, children_now=have)
        elem = kids.GetElement(i)
    if virtual:
        pat = elem.GetCurrentPattern(_M.UIA_ItemContainerPatternId).QueryInterface(
            _M.IUIAutomationItemContainerPattern)
        prev = comtypes.POINTER(_M.IUIAutomationElement)()
        for _ in range(int(virtual) + 1):
            prev = pat.FindItemByProperty(prev, 0, comtypes.automation.VARIANT())
            if not prev:
                raise ChopperError(Code.UIA, "ref is stale: virtual item gone", ref=ref)
        elem = prev
        try:
            elem.GetCurrentPattern(_M.UIA_VirtualizedItemPatternId).QueryInterface(
                _M.IUIAutomationVirtualizedItemPattern).Realize()
        except Exception:
            pass  # already realized
    if (elem.CurrentName or "", elem.CurrentControlType) != (known.name, known.role_key):
        raise ChopperError(Code.UIA, "ref is stale: element name or type changed; call find_elements again",
                           ref=ref, expected_type=known.role)
    return UIAWrapper(UIAElementInfo(elem))
