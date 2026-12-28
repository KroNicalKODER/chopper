"""Chopper MCP server (stdio): desktop, browser and terminal surfaces.

The browser is Python Playwright driven in-process (surfaces/browser); the agent
talks to it only through Chopper's discovery and browser_* tools.
"""
from __future__ import annotations

import atexit
from contextlib import asynccontextmanager
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from ..core.logging_setup import get_logger
from ..core.paths import DOWNLOADS_DIR, LOGS_DIR, ensure_dirs
from ..surfaces.browser import surface as browser
from ..surfaces.desktop import session as sessions
from ..surfaces.terminal import runner
from . import (tools_agents, tools_browser, tools_chops, tools_desktop, tools_discovery, tools_packs, tools_tasks,
               tools_terminal)

# Sent to every MCP client on connect. Edit PLAYBOOK.md, then reconnect the server.
INSTRUCTIONS = (
    (Path(__file__).with_name("PLAYBOOK.md")).read_text(encoding="utf-8")
    .replace("{downloads_dir}", str(DOWNLOADS_DIR)).strip()
)


def _cleanup() -> None:
    runner.cancel_running()
    sessions.end_all_sessions()
    browser.shutdown()


@asynccontextmanager
async def _lifespan(_server: MCPServer):
    ensure_dirs()
    logger = get_logger("chopper.mcp", LOGS_DIR / "mcp_server.log")
    logger.info("chopper mcp server starting")
    try:
        yield {}
    finally:
        logger.info("chopper mcp server stopping; reaping sessions")
        _cleanup()


def build_server() -> MCPServer:
    server = MCPServer(
        name="chopper",
        title="Chopper OS automation",
        version="0.1.1",
        instructions=INSTRUCTIONS,
        lifespan=_lifespan,
    )
    recording = tools_chops.Recording(server)
    for module in (tools_desktop, tools_discovery, tools_browser, tools_terminal, tools_chops, tools_tasks, tools_agents,
                   tools_packs):
        module.register(recording)
    return server


def main() -> None:
    atexit.register(_cleanup)
    build_server().run("stdio")


if __name__ == "__main__":
    main()
