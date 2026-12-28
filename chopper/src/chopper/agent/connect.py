"""What to paste into another agent's settings so that it can use this Chopper over MCP. Chopper writes none of them itself."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from ..core.settings import tasks_settings
from .catalog import SERVER

# A server started by another program must know this app's folders and port, or its questions never show up here
_SAME = ("CHOPPER_VIEWER_PORT", "CHOPPER_HOME", "CHOPPER_DATA_DIR", "CHOPPER_LOGS_DIR", "CHOPPER_ARTIFACTS_DIR",
         "CHOPPER_DB", "CHOPPER_VAULT_DB")


def server_entry() -> dict[str, Any]:
    """Started with this Chopper's own Python (python.exe: the app itself may run without a console in pythonw.exe)."""
    return {"command": str(Path(sys.executable).with_name("python.exe")), "args": ["-m", "chopper.mcp.server"],
            "env": {"PYTHONUTF8": "1", **{k: os.environ[k] for k in _SAME if k in os.environ}}}


def _json(key: str = "mcpServers", **extra: Any) -> str:
    return json.dumps({key: {SERVER: {**extra, **server_entry()}}}, indent=2, ensure_ascii=False)


def _toml() -> str:
    """Codex ends a tool call after 60 s and a start after 10 s by default; waiting for the user takes longer."""
    e = server_entry()
    q = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731  a JSON string or list is valid TOML too
    env = "\n".join(f"{k} = {q(v)}" for k, v in e["env"].items())
    return (f"[mcp_servers.{SERVER}]\ncommand = {q(e['command'])}\nargs = {q(e['args'])}\nstartup_timeout_sec = 60\n"
            f"tool_timeout_sec = {tasks_settings().wait_max_s + 60:.0f}\n\n[mcp_servers.{SERVER}.env]\n{env}\n")


def options() -> list[dict[str, str]]:
    std = _json()
    return [{"id": i, "name": n, "where": w, "text": t} for i, n, w, t in (
        ("claude-code", "Claude Code", ".mcp.json in your project's folder", std),
        ("codex", "OpenAI Codex", r"%USERPROFILE%\.codex\config.toml", _toml()),
        ("gemini", "Gemini CLI", r"%USERPROFILE%\.gemini\settings.json", std),
        ("cursor", "Cursor", r"%USERPROFILE%\.cursor\mcp.json", std),
        ("vscode", "VS Code", r".vscode\mcp.json in your project's folder", _json("servers", type="stdio")),
        ("kiro", "Kiro", r"%USERPROFILE%\.kiro\settings\mcp.json", std),
        ("other", "Another agent", "its MCP settings; most use this form", std))]
