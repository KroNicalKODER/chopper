"""End-to-end check of find_elements / find_near / select_item / get_ui_tree through the real
MCP server on a hidden desktop, using File Explorer opened at This PC.

Run: .\\.venv\\Scripts\\python.exe probes\\verify_find_elements.py   (cwd = chopper/)
"""
import asyncio
import json
import time

import os
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server


def body(res):
    return json.loads(res.content[0].text)


async def call(s, name, **args):
    t = time.monotonic()
    out = body(await s.call_tool(name, args))
    print(f"\n== {name} {json.dumps({k: v for k, v in args.items() if k != 'session_id'})} "
          f"({time.monotonic() - t:.1f}s) ok={out['ok']}")
    print(json.dumps(out["data"] if out["ok"] else out["error"], indent=1)[:2500])
    return out


async def main():
    s = build_server()
    sid = (await call(s, "start_session", isolated=True))["data"]["session_id"]
    try:
        la = await call(s, "launch_app", session_id=sid, argv=["explorer.exe", "shell:MyComputerFolder"])
        hwnd = la["data"]["window"]["hwnd"]
        await call(s, "get_ui_tree", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd})
        await call(s, "get_ui_tree", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd}, debug=True, depth=2, max_nodes=25)
        found = await call(s, "find_elements", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd}, keywords=["downloads", "zzqx-nothing"])
        matches = [m for r in found["data"]["results"] for m in r["matches"]]
        nav = next((m for m in matches if "select" in m["actions"]), None)
        if matches:
            await call(s, "find_near", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd}, ref=matches[0]["ref"])
        if nav:
            await call(s, "select_item", session_id=sid, hwnd=hwnd, query={"ref": nav["ref"]},
                       expect={"title_contains": "Downloads"}, settle_s=1.5)
            await call(s, "get_ui_tree", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd})
            # files in Downloads, including ones scrolled out of view (virtualized list items)
            await call(s, "find_elements", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd},
                       keywords=["audacity-win-3.7.1-64bit.exe", "kdenlive", "node-v22"])
        await call(s, "find_elements", target={"surface": "desktop", "session_id": sid, "hwnd": hwnd}, keywords=["downloads"], page=2)
    finally:
        await call(s, "end_session", session_id=sid)


asyncio.run(main())
