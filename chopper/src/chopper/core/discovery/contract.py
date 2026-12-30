"""Discovery contracts shared by every surface (design.md, "Element discovery")."""
from __future__ import annotations

from typing import Annotated, Any, Iterator, Literal, Protocol, Union

from pydantic import BaseModel, Field

from .model import Node


class DesktopTarget(BaseModel):
    surface: Literal["desktop"]
    session_id: str
    hwnd: int


class BrowserTarget(BaseModel):
    surface: Literal["browser"]
    window: str = "main"  # each task works in its own browser window


Target = Annotated[Union[DesktopTarget, BrowserTarget], Field(discriminator="surface")]


class TreeSource(Protocol):
    """One surface's tree. iter_nodes yields breadth-first, parents before children,
    each Node with its parent ref set. The engine may stop consuming early."""

    key: str
    whole: bool  # the tree is in memory anyway: always read all of it, so twins can be counted

    def iter_nodes(self) -> Iterator[Node]: ...


class DiscoverySurface(Protocol):
    """What the MCP discovery tools call. Returns raw (unredacted) result envelopes."""

    def find_elements(self, target: Any, keywords: list[str], page: int) -> dict[str, Any]: ...

    def find_near(self, target: Any, ref: str, keywords: list[str] | None, control_type: str | None,
                  limit: int) -> dict[str, Any]: ...

    def get_ui_tree(self, target: Any, debug: bool, start_ref: str, depth: int,
                    max_nodes: int) -> dict[str, Any]: ...

    def state_hash(self, session_id: str | None) -> str | None:
        """Hash of names, values and states of everything the surface shows (desktop: every visible window
        of the session; browser: url + page). In process only, never returned to agents; None = unavailable."""
        ...
