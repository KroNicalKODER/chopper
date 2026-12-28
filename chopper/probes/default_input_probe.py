"""Probe: Default-desktop gate + physical click/type_keys, through the MCP tool layer.

WARNING: opens Character Map on the user's live screen and moves the real mouse.
Rerun:  .\\.venv\\Scripts\\python.exe probes\\default_input_probe.py   (cwd = chopper/)
"""
from __future__ import annotations

import asyncio
import json

import os
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server

TEXT = "Chopper real input {x}+1"


async def main() -> None:
    server = build_server()

    async def call(name: str, **args):
        res = await server.call_tool(name, args)
        s = res.structured_content or json.loads(res.content[0].text)
        return s.get("result", s)

    out: dict = {}
    gate = await call("start_session", isolated=False)  # B10: an approve task; reject it in the Chopper app
    out["gate_held"] = (not gate["ok"]) and gate["error"]["code"] == "APPROVAL"
    print("Reject the live-desktop task in the Chopper app now.")
    await call("wait_for_user_tasks", task_ids=[gate["error"]["details"]["task_id"]], timeout_s=300)

    iso = await call("start_session")
    sid = iso["data"]["session_id"]
    win = (await call("launch_app", session_id=sid, argv=["charmap.exe"]))["data"]["window"]
    r = await call("type_keys", session_id=sid, hwnd=win["hwnd"], text="x", expect={"title_contains": ""})
    out["named_desktop_refused"] = (not r["ok"]) and r["error"]["code"] == "UNPROVEN"
    await call("end_session", session_id=sid)

    asked = await call("start_session", isolated=False)
    print("Approve the live-desktop task in the Chopper app now.")
    done = await call("wait_for_user_tasks", task_ids=[asked["error"]["details"]["task_id"]], timeout_s=300)
    live = done["data"]["tasks"][0]["result"]
    sid = live["data"]["session_id"]
    out["physical_input_flag"] = live["data"]["physical_input"]
    try:
        win = (await call("launch_app", session_id=sid, argv=["charmap.exe"]))["data"]["window"]
        hwnd = win["hwnd"]
        found = (await call("find_elements", session_id=sid, hwnd=hwnd,
                            keywords=["Characters to copy", "Advanced view"]))["data"]
        refs = {r["keyword"]: r["matches"][0]["ref"] for r in found["results"]}
        edit, box = refs["Characters to copy"], refs["Advanced view"]
        # charmap persists this checkbox across launches: normalise to Off, click On, click back Off.
        await call("toggle_control", session_id=sid, hwnd=hwnd, query={"ref": box}, expect_state=0)
        clicks = [await call("click", session_id=sid, hwnd=hwnd, query={"ref": box},
                             expect={"query": {"ref": box}, "toggle_state_equals": s}) for s in (1, 0)]
        out["click_checkbox"] = all(c["ok"] for c in clicks) or [c["error"] for c in clicks]
        t = await call("type_keys", session_id=sid, hwnd=hwnd, query={"ref": edit}, text=TEXT,
                       expect={"query": {"ref": edit}, "value_contains": TEXT})
        out["type_text"] = t["ok"] or t["error"]
        k = await call("type_keys", session_id=sid, hwnd=hwnd, query={"ref": edit}, keys="^a{DELETE}",
                       expect={"query": {"ref": edit}, "value_equals": "\r"})  # empty RichEdit reads "\r"
        out["type_shortcut"] = k["ok"] or k["error"]
    finally:
        e = await call("end_session", session_id=sid)
        out["cleanup_all_ok"] = e["data"].get("all_ok")
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
