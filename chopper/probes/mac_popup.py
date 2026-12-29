"""Chopper as an agent uses it (server, app, a command, a page in a real window), with nothing else running in Python.
For the Mac test: a picture of the screen afterwards shows whether the system asked the user something.
Run: python probes/mac_popup.py
"""
import asyncio
import os
import subprocess
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

d = tempfile.mkdtemp()
os.environ.update(CHOPPER_DATA_DIR=d, CHOPPER_LOGS_DIR=d + "/logs", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_VIEWER_PORT="8832",
                  CHOPPER_AGENT_ADAPTER="stub", CHOPPER_SCREENS_HANDOVER="false")


async def main():
    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"])
    try:
        server = StdioServerParameters(command=sys.executable, args=["-m", "chopper.mcp.server"], env=dict(os.environ))
        async with stdio_client(server) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            for tool, args in (("run_command", {"argv": ["uname", "-a"]}), ("browser_navigate", {"url": "https://example.com"}),
                               ("web_search", {"query": "weather"})):
                print(tool, (await s.call_tool(tool, args)).content[0].text[:12].replace("\n", " "), flush=True)
            await asyncio.sleep(15)
    finally:
        app.terminate()


asyncio.run(main())
