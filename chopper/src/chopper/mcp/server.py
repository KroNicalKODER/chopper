"""Chopper MCP server (stdio): desktop, browser and terminal surfaces.

The browser is Python Playwright driven in-process (surfaces/browser); the agent
talks to it only through Chopper's discovery and browser_* tools.
"""
from __future__ import annotations

import atexit
import re
from contextlib import asynccontextmanager
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .. import __version__
from ..core import first_run
from ..core.logging_setup import get_logger
from ..core.paths import DOWNLOADS_DIR, LOGS_DIR, ensure_dirs
from ..surfaces.browser import surface as browser
from ..surfaces.desktop import AVAILABLE as DESKTOP, sessions
from ..surfaces.terminal import runner
from . import tools_agents, tools_browser, tools_chops, tools_discovery, tools_packs, tools_tasks, tools_terminal

if DESKTOP:
    from . import tools_desktop

# Sent to every MCP client on connect. Edit PLAYBOOK.md, then reconnect the server.
def _instructions(desktop: bool) -> str:
    """The parts between <!-- desktop --> marks are for a computer with a desktop backend, <!-- no desktop --> for the others."""
    text = Path(__file__).with_name("PLAYBOOK.md").read_text(encoding="utf-8")
    text = re.sub(r"<!-- %s -->\n.*?<!-- end -->\n" % ("no desktop" if desktop else "desktop"), "", text, flags=re.S)
    return re.sub(r"<!-- [a-z ]+ -->\n", "", text).replace("{downloads_dir}", str(DOWNLOADS_DIR)).strip()


INSTRUCTIONS = _instructions(DESKTOP)


def _cleanup() -> None:
    runner.cancel_running()
    sessions.end_all_sessions()
    browser.shutdown()


@asynccontextmanager
async def _lifespan(_server: MCPServer):
    ensure_dirs()
    logger = get_logger("chopper.mcp", LOGS_DIR / "mcp_server.log")
    logger.info("chopper mcp server starting")
    first_run.start()  # by pip the agent may come before the app
    try:
        yield {}
    finally:
        logger.info("chopper mcp server stopping; reaping sessions")
        _cleanup()


def build_server() -> MCPServer:
    server = MCPServer(
        name="chopper",
        title="Chopper OS automation",
        version=__version__,
        instructions=INSTRUCTIONS,
        lifespan=_lifespan,
    )
    recording = tools_chops.Recording(server)
    for module in (*((tools_desktop,) if DESKTOP else ()), tools_discovery, tools_browser, tools_terminal, tools_chops, tools_tasks, tools_agents,
                   tools_packs):
        module.register(recording)
    return server


def main() -> None:
    atexit.register(_cleanup)
    build_server().run("stdio")


if __name__ == "__main__":
    main()
