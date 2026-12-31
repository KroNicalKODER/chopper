"""An agent CLI as the hosted agent: one headless process per chat, stream-json in and out.

It gets Chopper's MCP tools only (--strict-mcp-config, --tools "", --allowedTools mcp__chopper__*), so in the chat it
cannot run shell commands or edit files. Its MCP server is its own child process: sessions and held runs live as long
as the conversation does.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..core.osys import NO_WINDOW, WINDOWS, kill_tree
from ..core.paths import DATA_DIR, LOGS_DIR
from ..core.settings import agent_settings
from . import AgentEvent, EventLog, Metered, known_terms_file
from .jobs import GO_ON

SYSTEM = ("You are the agent hosted inside the Chopper app. The user watches the hidden desktops, the browser, "
          "the runs and the terminal live next to this chat. Act only through Chopper's tools and follow the instructions "
          "of the chopper MCP server. Keep replies short. Ask the user before anything that needs approval.")
_PREFIX = "mcp__chopper__"


def mcp_config_file() -> Path:
    """Chopper's MCP server for the CLI. Other agent hosts can use the same file."""
    from .connect import server_entry
    path = DATA_DIR / "agent" / "mcp.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": {"chopper": server_entry()}}, indent=2), encoding="utf-8")
    return path


def find_cli() -> str:
    cfg = agent_settings().cli
    if cfg:
        return cfg
    found = shutil.which("claude")
    if found:
        return found
    # shortcut: falls back to the VS Code extension's bundled CLI; set CHOPPER_AGENT_CLI on other setups
    bundled = Path.home().glob(".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude" + (".exe" if WINDOWS else ""))
    ranked = sorted(bundled, key=lambda p: [int(x) for x in re.findall(r"\d+", p.parts[-4])])
    if not ranked:
        raise FileNotFoundError("agent CLI not found; set CHOPPER_AGENT_CLI")
    return str(ranked[-1])


class CliAgentAdapter(Metered):
    id = "agent-cli"

    def __init__(self, system_extra: str = "", env: dict[str, str] | None = None, store: Path | None = None,
                 label: str = "The agent", budget: float = 0.0, fast: bool = False) -> None:
        self.fast = fast
        self.system = SYSTEM + (" " + system_extra if system_extra else "")
        self.extra_env = env or {}
        self.log = EventLog(store)
        self._meter(label, budget)
        self._cap: float | None = None  # the running process stops by itself at this cost, also within a turn
        self._total_usd = 0.0  # the CLI reports a running total per process
        self.busy = False
        self._session_file = store.with_suffix(".session") if store else None
        self.session_id: str | None = (self._session_file.read_text(encoding="utf-8").strip() or None
                                       if self._session_file and self._session_file.exists() else None)
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def _start(self) -> subprocess.Popen:
        cfg = agent_settings()
        cwd = DATA_DIR / "agent"  # neutral: the repo's own agent rules are for developing Chopper, not for operating it
        cwd.mkdir(parents=True, exist_ok=True)
        argv = [find_cli(), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--mcp-config", cfg.mcp_config or str(mcp_config_file()), "--strict-mcp-config",
                "--tools", "", "--allowedTools", cfg.allowed_tools, "--append-system-prompt", self.system]
        if cfg.model:
            argv += ["--model", cfg.model]
        if self.fast and cfg.fast_effort:
            argv += ["--effort", cfg.fast_effort]
        self._cap = self.usage.left
        if self._cap is not None:
            argv += ["--max-budget-usd", f"{max(self._cap, 0.01):.4f}"]
        if self.session_id:
            argv += ["--resume", self.session_id]  # the process died: continue the same conversation
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        log = open(LOGS_DIR / "agent_cli.log", "ab")
        wait = f"{cfg.start_timeout_s * 1000:.0f}"  # else the CLI begins after a moment, with or without Chopper's tools
        env = {"MCP_CONNECTION_NONBLOCKING": "0", "MCP_CONNECT_TIMEOUT_MS": wait, "MCP_TIMEOUT": wait,
               **os.environ, "CHOPPER_REDACT_KNOWN_TERMS_FILE": str(known_terms_file()),  # its MCP server inherits it
               **self.extra_env}
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                creationflags=NO_WINDOW)
        self._total_usd = 0.0
        _note(f"started pid {proc.pid}" + (f", resuming {self.session_id}" if self.session_id else ""))
        if self.session_id:
            self.log.add("error", text="The agent process had ended; it was restarted and the conversation resumed. "
                                       "Desktop sessions it had open were closed with it.")
        threading.Thread(target=self._read, args=(proc,), daemon=True, name="chopper-agent-reader").start()
        return proc

    def _deliver(self, message: str) -> None:
        if self._cap is not None and self._total_usd >= self._cap and self._proc is not None:
            self.stop()  # that process may spend nothing more; the user let it go on, so a new one does
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._proc = self._start()
            self.busy = True
            self.log.add("user", text=message)
            line = json.dumps({"type": "user", "message": {"role": "user", "content": message}})
            self._proc.stdin.write((line + "\n").encode("utf-8"))
            self._proc.stdin.flush()

    def events(self, since: int) -> list[AgentEvent]:
        return self.log.since(since)

    def _read(self, proc: subprocess.Popen) -> None:
        for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            self._handle(msg)
        code = proc.wait()
        _note(f"pid {proc.pid} exited with code {code}" + (" while working" if self.busy else " while idle"))
        if self.busy:
            self.log.add("error", text=f"agent process exited (code {code}); send again to resume", data={"crashed": True})
            self.busy = False

    def _handle(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "system" and msg.get("subtype") == "init" and any(s.get("status") != "connected" for s in msg.get("mcp_servers") or []):
            self.log.add("error", text="Chopper's tools did not start in time, so the agent was stopped before it did anything. "
                                       "The computer may be very busy; send your message again.")
            self.busy = False
            proc, self._proc = self._proc, None
            if proc is not None:
                kill_tree(proc)
        elif kind == "system" and msg.get("subtype") == "init":
            self.session_id = msg.get("session_id")
            if self._session_file and self.session_id:
                self._session_file.write_text(self.session_id, encoding="utf-8")
        elif kind == "assistant":
            for c in msg["message"].get("content", []):
                if c.get("type") == "text" and c["text"].strip():
                    self.log.add("text", text=c["text"])
                elif c.get("type") == "tool_use":
                    self.log.add("tool_call", tool=c["name"].removeprefix(_PREFIX),
                                 data={"id": c.get("id"), "input": c.get("input", {})})
        elif kind == "user":
            for c in msg["message"].get("content", []) if isinstance(msg["message"].get("content"), list) else []:
                if c.get("type") == "tool_result":
                    self.log.add("tool_result", ok=not c.get("is_error") and _envelope_ok(c.get("content")),
                                 data={"id": c.get("tool_use_id")})
        elif kind == "result":
            total = msg.get("total_cost_usd")
            cut = msg.get("subtype") == "error_max_budget_usd"
            if cut and self._cap is not None:
                total = max(total or 0.0, self._cap)  # it is used up, whatever small rest it reports
            turn = None if total is None else max(total - self._total_usd, 0.0)
            self._total_usd = total if total is not None else self._total_usd
            self._turn_done(not msg.get("is_error"), msg.get("result") or "", turn,
                            {"cost_usd": total, "turns": msg.get("num_turns")})
            self.busy = False
            if cut:  # cut in the middle of its work: ask now, not at the next message
                self.send(GO_ON)

    def stop(self) -> None:
        """Close stdin so the CLI and its MCP server end their sessions; kill the tree if it hangs."""
        self._drop_question()
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        _note(f"stop requested for pid {proc.pid} (Stop button or app exit)")
        try:
            proc.stdin.close()
            proc.wait(timeout=agent_settings().stop_wait_s)
        except (OSError, subprocess.TimeoutExpired):
            kill_tree(proc)
        self.busy = False


def _note(text: str) -> None:
    """Lifecycle line in the agent log, so a restart can be explained afterwards."""
    with open(LOGS_DIR / "agent_cli.log", "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} chopper: {text}\n")


def _envelope_ok(content: Any) -> bool:
    """Chopper tool results are {ok, ...} envelopes inside the tool_result text."""
    text = content if isinstance(content, str) else "".join(
        c.get("text", "") for c in content or [] if isinstance(c, dict))
    try:
        return bool(json.loads(text).get("ok"))
    except (ValueError, AttributeError):
        return True
