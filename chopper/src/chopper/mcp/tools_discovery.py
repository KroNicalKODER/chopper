"""Element discovery tools, one contract for every surface (core/discovery).

target selects the surface; each DiscoverySurface returns raw envelopes and this
boundary resolves inbound placeholders and redacts everything outbound.
"""
from __future__ import annotations

import hashlib
from typing import Any

from ..core.discovery import BrowserTarget, DesktopTarget, DiscoverySurface, Target, engine
from ..core import guard
from ..core.errors import ChopperError
from ..core.redaction import get_redactor
from ..core.redaction.boundary import redact_result
from ..core.result import err
from ..surfaces.browser.surface import BrowserDiscovery
from ..surfaces.desktop import AVAILABLE as DESKTOP, sessions

if DESKTOP:
    from ..surfaces.desktop.protocol import Op
    from .tools_desktop import _call
else:
    Target = BrowserTarget  # what the agent is told it can aim at


class DesktopDiscovery:
    """Forwards to the session's worker, where the UIA tree and the engine live."""

    def find_elements(self, target: DesktopTarget, keywords: list[str], page: int) -> dict[str, Any]:
        return _call(target.session_id, Op.FIND_ELEMENTS,
                     {"hwnd": target.hwnd, "keywords": keywords, "page": page}, timeout=60.0)

    def find_near(self, target: DesktopTarget, ref: str, keywords: list[str] | None, control_type: str | None,
                  limit: int | None) -> dict[str, Any]:
        return _call(target.session_id, Op.FIND_NEAR, {"hwnd": target.hwnd, "ref": ref, "keywords": keywords,
                                                       "control_type": control_type, "limit": limit}, timeout=60.0)

    def get_ui_tree(self, target: DesktopTarget, debug: bool, start_ref: str, depth: int,
                    max_nodes: int) -> dict[str, Any]:
        return _call(target.session_id, Op.GET_UI_TREE, {"hwnd": target.hwnd, "debug": debug, "start_ref": start_ref,
                                                         "depth": depth, "max_nodes": max_nodes}, timeout=60.0)


    def state_hash(self, session_id: str | None) -> str | None:
        try:  # straight to the worker: the hash is internal and must not pass the redactor
            out = sessions.get(session_id).client.call(Op.STATE_HASH, {}, timeout=60.0)
        except Exception:
            return None
        return out["data"]["hash"] if out.get("ok") else None


SURFACES: dict[str, DiscoverySurface] = {"browser": BrowserDiscovery(), **({"desktop": DesktopDiscovery()} if DESKTOP else {})}

_TARGET_HELP = ('target is ' + ('{"surface": "desktop", "session_id": ..., "hwnd": ...} for a window, or ' if DESKTOP else "")
                + '{"surface": "browser", "window": "main"} for a browser window\'s page (open one with browser_navigate).')
_DESKTOP_HELP = ('Desktop actions (invoke, toggle, select, expand, value, realize) take {"ref": ...} as the '
                 "query of invoke, select_item, toggle_control, set_value, post_text or set_control_text. ") if DESKTOP else ""


def state_hash(session_ids: list[str], browser_windows: list[str]) -> str | None:
    """Internal, not an MCP tool: the replay guard's view of a held run (DB.md D19/D20)."""
    parts = [SURFACES["desktop"].state_hash(s) for s in sorted(session_ids)]
    parts += [SURFACES["browser"].state_hash(w) for w in sorted(browser_windows)]
    return None if None in parts else hashlib.sha256("|".join(parts).encode()).hexdigest()


def _out(result: dict[str, Any]) -> dict[str, Any]:
    """Redact whole labels, then shorten them, so a cut never splits a name before redaction sees it."""
    def walk(v: Any) -> Any:
        if isinstance(v, str):
            return engine.shorten_labels(v)
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return [walk(x) for x in v] if isinstance(v, list) else v
    result = redact_result(result)
    if result.get("data"):
        result["data"] = walk(result["data"])
    return result


def _resolve(keywords: list[str] | None) -> list[str] | None:
    return [get_redactor().resolve(k) for k in keywords] if keywords else None


def register(server) -> None:
    @server.tool(
        name="find_elements",
        description=(
            "Find UI elements by keywords on any surface. " + _TARGET_HELP + "\n"
            "Pass several keywords for what you are looking for (e.g. [\"downloads\", \"download\"]). "
            "Chopper searches the whole tree in process (" + ("desktop: UIA incl. virtualized list items; " if DESKTOP else "") +
            "browser: accessibility snapshot) breadth-first and returns up to 5 matches per keyword, "
            "best first. Keywords with no match are omitted. Each match has a ref, its path from the "
            "root, the actions it supports and a score (100 = exact name). Page 1 stops early once a "
            "keyword has 3 exact, actionable matches; if 'more' lists a keyword, call again with page=2.\n"
            + _DESKTOP_HELP +
            "Browser actions (click, type) are browser_click / browser_type with ref. A ref is checked "
            "against the live UI before acting; if it changed, the action fails and you should search "
            "again. Paths are redacted; placeholders like {{USERNAME_1}} can be used as keywords."
        ),
    )
    def find_elements(target: Target, keywords: list[str], page: int = 1) -> dict[str, Any]:
        if not keywords or not all(isinstance(k, str) and k.strip() for k in keywords):
            return err("POLICY", "keywords must be a non-empty list of non-empty strings")
        if page < 1:
            return err("POLICY", "page must be >= 1")
        try:
            kws = _resolve([k.strip() for k in keywords])
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)
        out = _out(SURFACES[target.surface].find_elements(target, kws, page))
        if target.surface == "desktop":
            guard.remember_desktop(target.session_id, target.hwnd, out)  # the guard needs each ref's type and name
        return out

    @server.tool(
        name="find_near",
        description=(
            "List the elements around a ref from find_elements: its siblings, children, parent and "
            "elements close to it on screen, nearest first, each with relation, direction (left/"
            "right/above/below) and gap_px. Use it to find the edit box next to a label, the button "
            "under a heading, and so on. " + _TARGET_HELP + " Optional keywords and control_type (UIA "
            "control type or ARIA role) filter the results; limit defaults to 5."
        ),
    )
    def find_near(target: Target, ref: str, keywords: list[str] | None = None, control_type: str | None = None,
                  limit: int | None = None) -> dict[str, Any]:
        if not ref:
            return err("POLICY", "ref must be a ref string from find_elements")
        try:
            kws = _resolve(keywords)
        except ChopperError as exc:
            return err(exc.code, exc.message, exc.details)
        return _out(SURFACES[target.surface].find_near(target, ref, kws, control_type, limit))

    @server.tool(
        name="get_ui_tree",
        description=(
            "Cheap screen check: returns node_count and changed (true if the tree differs from the last "
            "get_ui_tree call for this target, null on the first call). " + _TARGET_HELP + "\n"
            "To find elements, use find_elements, not this. debug=true additionally returns a redacted "
            "outline of a range you choose: start_ref (default '0' = root), depth and max_nodes, capped "
            "by Chopper config. Only use debug when the user asks for debug mode."
        ),
    )
    def get_ui_tree(target: Target, debug: bool = False, start_ref: str = "0", depth: int = 3,
                    max_nodes: int = 60) -> dict[str, Any]:
        return _out(SURFACES[target.surface].get_ui_tree(target, debug, start_ref, depth, max_nodes))
