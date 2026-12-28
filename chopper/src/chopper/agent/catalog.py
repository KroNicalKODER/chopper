"""The AIs that can be hosted in the chat besides the default CLI agent: how each is started, kept to Chopper's tools
and signed in. All speak the Agent Client Protocol (acp_agent.py). Adding one = one entry here.

Two locks for each: its own settings switch its other tools off, and AcpAdapter allows only calls that `tool` recognises.
`tool` gives a Chopper tool's name, "" for something harmless that is no tool, None for anything else. It reads fields the
AI program fills in itself; never a title, which can hold text the model wrote.
"""
from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.paths import DATA_DIR
from ..core.settings import agent_settings

SERVER = "chopper"  # the name of Chopper's MCP server in every session
DEFAULT = "agent-cli"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _gemini_tool(call: dict[str, Any]) -> str | None:
    mcp = _dict(_dict(_dict(call.get("_meta")).get("gemini-cli")).get("mcp"))
    return mcp.get("tool_name") if mcp.get("server_name") == SERVER else None


def _codex_tool(call: dict[str, Any]) -> str | None:
    raw, meta = _dict(call.get("rawInput")), _dict(call.get("_meta"))
    if meta.get("is_mcp_tool_call") and raw.get("server") == SERVER:
        return raw.get("tool")
    if meta.get("is_mcp_tool_approval") and raw.get("serverName") == SERVER:
        return "a Chopper tool"  # an approval that names no tool; the call itself follows
    if (call.get("kind") == "think" and not raw) or set(raw) == {"durationMs"}:
        return ""  # it shortened its own memory, or paused: no tool
    return None


def _named_tool(call: dict[str, Any]) -> str | None:
    """For an AI whose format is not published: its own `name` field only. An unknown shape is refused, not guessed."""
    name = str(call.get("name") or "")
    for prefix in (f"mcp__{SERVER}__", f"mcp_{SERVER}_", f"@{SERVER}/", f"{SERVER}/"):
        if name.startswith(prefix):
            return name.removeprefix(prefix)
    return None


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _gemini_env(home: Path) -> dict[str, str]:
    """Its own home (not the user's Gemini settings and extensions); only Chopper's tools exist for the model."""
    policy = _write(home / "chopper-policy.toml",
                    f'[[rule]]\nmcpName = "{SERVER}"\ndecision = "ask_user"\npriority = 900\n\n'  # asks us: we see which tool
                    '[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 100\n')
    settings = _write(home / "chopper-settings.json", json.dumps({
        "privacy": {"usageStatisticsEnabled": False}, "telemetry": {"enabled": False},
        "general": {"enableAutoUpdate": False, "enableAutoUpdateNotification": False},
        "security": {"folderTrust": {"enabled": False}}, "adminPolicyPaths": [str(policy)]}, indent=2))
    return {"GEMINI_CLI_HOME": str(home), "GEMINI_CLI_SYSTEM_SETTINGS_PATH": str(settings),
            "GEMINI_TELEMETRY_ENABLED": "false"}


def _codex_env(home: Path) -> dict[str, str]:
    off = ("shell_tool", "unified_exec", "view_image", "multi_agent", "apps", "hooks", "remote_plugin")
    home.mkdir(parents=True, exist_ok=True)
    return {"CODEX_HOME": str(home), "INITIAL_AGENT_MODE": "read-only", "CODEX_CONFIG": json.dumps({
        "web_search": "disabled", "features": dict.fromkeys(off, False), "analytics": {"enabled": False},
        "feedback": {"enabled": False}, "check_for_update_on_startup": False})}


def _kiro_env(home: Path) -> dict[str, str]:
    """An agent profile that has Chopper's tools and nothing else; Kiro finds it in the folder it is started in."""
    _write(home / ".kiro" / "agents" / "chopper.json", json.dumps({
        "name": "chopper", "description": "Works only through Chopper", "tools": [f"@{SERVER}"],
        "includeMcpJson": False}, indent=2))
    return {}


@dataclass(frozen=True)
class AI:
    id: str
    name: str
    exe: str  # looked up on PATH
    args: tuple[str, ...]
    install: str  # shown to the user; Chopper installs nothing
    url: str
    tool: Callable[[dict[str, Any]], str | None]
    env: Callable[[Path], dict[str, str]] = lambda home: {}
    auth: str = ""  # ACP sign-in method that opens the user's browser
    login: tuple[str, ...] = ()  # or: a sign-in command, run in a window of its own
    setup: tuple[str, ...] = ()  # run before each start (a switch that exists only as a command)
    note: str = ""

    def command(self) -> str | None:
        return agent_settings().commands.get(self.id) or shutil.which(self.exe)

    @property
    def home(self) -> Path:
        return DATA_DIR / "agent" / self.id


CATALOG: dict[str, AI] = {a.id: a for a in (
    AI("codex", "OpenAI Codex", "codex-acp", (), "npm install -g @agentclientprotocol/codex-acp",
       "https://github.com/agentclientprotocol/codex-acp", _codex_tool, _codex_env, auth="chat-gpt",
       note="Uses your ChatGPT plan."),
    AI("gemini", "Google Gemini", "gemini", ("--acp",), "npm install -g @google/gemini-cli",
       "https://geminicli.com/docs/", _gemini_tool, _gemini_env, auth="oauth-personal",
       note="For paid Google plans and API users; Google moved free accounts to Antigravity."),
    AI("kiro", "Kiro", "kiro-cli", ("acp", "--agent-engine", "v2", "--agent", "chopper"),
       "irm 'https://cli.kiro.dev/install.ps1' | iex", "https://kiro.dev/docs/cli/", _named_tool, _kiro_env,
       login=("login",), setup=("settings", "telemetry.enabled", "false"), note="Uses your Kiro credits."),
)}


def _default_there() -> bool:
    from .cli_agent import find_cli
    if agent_settings().adapter == "stub":
        return True
    try:
        return bool(find_cli())
    except FileNotFoundError:
        return False


def start_with() -> str:
    """The AI of a chat nobody chose one for: the configured one, or the first that is installed when that one is not."""
    want = agent_settings().adapter
    if want == "stub" or (CATALOG[want].command() if want in CATALOG else _default_there()):
        return want
    there = [DEFAULT] if _default_there() else [a.id for a in CATALOG.values() if a.command()]
    return there[0] if there else want


def available() -> list[dict[str, Any]]:
    """What the chat offers."""
    return [{"id": DEFAULT, "name": agent_settings().cli_name, "installed": _default_there(),
             "install": "irm https://claude.ai/install.ps1 | iex", "url": "https://code.claude.com/docs", "note": "", "modes": True},
            *({"id": a.id, "name": a.name, "installed": a.command() is not None, "install": a.install, "url": a.url,
               "note": a.note, "modes": False} for a in CATALOG.values())]


def server_env(extra: dict[str, str]) -> list[dict[str, str]]:
    """These AIs do not hand their own environment on to an MCP server: name what Chopper's needs."""
    keep = {k: v for k, v in os.environ.items() if k.startswith("CHOPPER_") or k == "PYTHONPATH"}
    return [{"name": k, "value": v} for k, v in {**keep, "PYTHONUTF8": "1", **extra}.items()]


if __name__ == "__main__":
    assert _gemini_tool({"_meta": {"gemini-cli": {"mcp": {"server_name": "chopper", "tool_name": "replay"}}}}) == "replay"
    assert _gemini_tool({"_meta": {"gemini-cli": {"mcp": {"server_name": "other", "tool_name": "replay"}}}}) is None
    assert _gemini_tool({"title": "replay (chopper MCP Server)"}) is None
    assert _codex_tool({"_meta": {"is_mcp_tool_call": True}, "rawInput": {"server": "chopper", "tool": "x"}}) == "x"
    assert _codex_tool({"kind": "execute", "rawInput": {"command": "chopper: replay"}}) is None
    assert _codex_tool({"kind": "think"}) == "" and _codex_tool({"kind": "think", "rawInput": {"prompt": "x"}}) is None
    assert _named_tool({"name": "@chopper/replay"}) == "replay" and _named_tool({"title": "@chopper/replay"}) is None
    print("catalog self-check PASS")
