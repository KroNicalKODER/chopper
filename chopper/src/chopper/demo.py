"""Filming setup for "Run, break, heal": `python -m chopper.demo [--no-open]`.

Starts every take from the same state: a fresh demo DB and test-app config under data/demo/ (the real data/chopper.db is
not touched), the order-form Chop recorded with a `name` param, then the Chopper app on that DB with its demo bar
(Run 4 rows, Chaos toggle). Demo chaos renames only "Customer name", so one repair fixes it.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import threading
from pathlib import Path

DEMO_DIR = Path(os.environ.get("CHOPPER_DEMO_DIR", Path(__file__).resolve().parents[3] / "data" / "demo"))
SLUG = "order-form"


def _prepare() -> Path:
    """Fresh demo dir and env; must run before the chopper modules that read paths are imported."""
    shutil.rmtree(DEMO_DIR, ignore_errors=True)  # only the demo's own scratch dir
    DEMO_DIR.mkdir(parents=True)
    os.environ["CHOPPER_DB"] = str(DEMO_DIR / "chopper.db")
    os.environ["CHOPPER_DEMO_CONFIG"] = str(DEMO_DIR / "form.json")
    from .testapp.__main__ import DEFAULT_CONFIG
    cfg = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    cfg["chaos"], cfg["chaos_changes"] = False, {"name_label": {"text": "Full name"}}
    config = DEMO_DIR / "form.json"
    config.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return config


async def _seed(config: Path) -> dict:
    from .mcp.server import build_server
    s = build_server()

    async def call(name: str, **args) -> dict:
        out = json.loads((await s.call_tool(name, args)).content[0].text)
        if not out["ok"]:
            raise RuntimeError(f"{name}: {out['error']}")
        return out["data"]

    async def ref(target: dict, keyword: str, action: str | None = None) -> dict:
        found = await call("find_elements", target=target, keywords=[keyword])
        return {"ref": next(m["ref"] for r in found["results"] for m in r["matches"] if not action or action in m["actions"])}

    await call("record_start", slug=SLUG, title="Enter one order into the order form", params={"name": "Example Customer"})
    sid = (await call("start_session"))["session_id"]
    try:
        hwnd = (await call("launch_app", session_id=sid, argv=[sys.executable, "-m", "chopper.testapp", "--config",
                                                               str(config)]))["window"]["hwnd"]
        t = {"surface": "desktop", "session_id": sid, "hwnd": hwnd}
        await call("set_value", session_id=sid, hwnd=hwnd, query=await ref(t, "Customer name", "value"),
                   value="Example Customer")
        await call("set_value", session_id=sid, hwnd=hwnd, query=await ref(t, "City", "value"), value="Main warehouse")
        await call("toggle_control", session_id=sid, hwnd=hwnd, query=await ref(t, "Express shipping"), expect_state=1)
        await call("invoke", session_id=sid, hwnd=hwnd, query=await ref(t, "Submit order"),
                   expect={"query": {"name": "Status: order submitted (express)"}, "exists": True})
        await call("run_command", argv=[sys.executable, "-c", "import time; print('saving order...'); time.sleep(3)"])
    finally:
        await call("end_session", session_id=sid)
    rec = await call("record_stop")
    from .db.models import Step
    from .db.store import SqliteChopStore
    with SqliteChopStore()._session() as db:  # a placeholder only resolves in this seeding process: the agent could not replay it
        leaked = [st.step_key for st in db.query(Step).all() if "{{" in json.dumps(st.inputs)]
    if leaked:
        raise RuntimeError(f"recorded steps hold redaction placeholders {leaked}; use values the redactor leaves alone")
    return rec


def main() -> None:
    config = _prepare()
    from .core.settings import guard_settings
    guard_settings().enabled = False  # seeding presses the test app's Submit by script; only in this process
    try:
        rec = asyncio.run(_seed(config))
    finally:
        guard_settings().enabled = True
    print(f"demo ready: {rec['slug']} v{rec['version']} ({rec['steps']} steps) in {DEMO_DIR}")
    from .viewer.lock import open_page
    from .viewer.server import main as serve
    if "--no-open" not in sys.argv:
        threading.Timer(1.0, open_page).start()
    serve()


if __name__ == "__main__":
    main()
