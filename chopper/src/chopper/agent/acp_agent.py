"""Any AI that speaks the Agent Client Protocol (JSON-RPC lines over stdin/stdout) as the hosted agent.

It gets Chopper's MCP server and no file or terminal access from Chopper. Its own tools are switched off in catalog.py;
here every question for permission is answered (Chopper's tools yes, anything else no), and an AI that runs a tool of
its own anyway is stopped. shortcut: that stop comes after the fact, for a tool the AI runs without asking.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any

from ..core.osys import NO_WINDOW, kill_tree
from ..core.paths import LOGS_DIR
from ..core.settings import agent_settings
from . import AgentEvent, EventLog, Metered, known_terms_file
from .catalog import AI, SERVER, server_env
from .cli_agent import SYSTEM, _envelope_ok, _note, mcp_config_file

_SIGN_IN = -32000  # the protocol's "authentication required"


class AcpError(Exception):
    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code


class AcpAdapter(Metered):
    def __init__(self, ai: AI, system_extra: str = "", env: dict[str, str] | None = None, store: Path | None = None,
                 label: str = "The agent", budget: float = 0.0) -> None:
        self.ai, self.id = ai, ai.id
        self.system = SYSTEM + (" " + system_extra if system_extra else "")
        self.extra_env = {"CHOPPER_AGENT_ID": ai.id, "CHOPPER_REDACT_KNOWN_TERMS_FILE": str(known_terms_file()), **(env or {})}
        self.log = EventLog(store)
        self._meter(label, budget)
        self.busy = False
        self._session_file = store.with_suffix(".session") if store else None
        self._saved = (self._session_file.read_text(encoding="utf-8").strip()
                       if self._session_file and self._session_file.exists() else "")
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._forget()

    def _forget(self) -> None:
        """What belongs to one process."""
        self._session = ""
        self._agent: dict[str, Any] = {}
        self._replies: dict[int, Future] = {}
        self._calls: dict[str, dict[str, Any]] = {}
        self._shown: set[str] = set()
        self._text: list[str] = []
        self._loading = self._stopping = False
        self._cost = self._counted = None

    # -- protocol ------------------------------------------------------------

    def _write(self, proc: subprocess.Popen, msg: dict[str, Any]) -> None:
        with self._lock:
            proc.stdin.write((json.dumps({"jsonrpc": "2.0", **msg}) + "\n").encode("utf-8"))
            proc.stdin.flush()

    def _call(self, method: str, params: dict[str, Any], timeout: float | None) -> dict[str, Any]:
        proc, reply = self._proc, Future()
        if proc is None:
            raise AcpError("stopped")
        with self._lock:
            n = max(self._replies, default=0) + 1
            self._replies[n] = reply
        try:
            self._write(proc, {"id": n, "method": method, "params": params})
            if proc.poll() is not None:
                raise OSError
            return reply.result(timeout) or {}
        except FutureTimeout:
            raise AcpError(f"no answer from {self.ai.name} in {timeout:.0f} s") from None
        except (OSError, ValueError):
            raise AcpError(f"{self.ai.name} ended") from None

    def _read(self, proc: subprocess.Popen, replies: dict[int, Future]) -> None:
        for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict) or proc is not self._proc:
                continue
            try:
                self._handle(proc, msg, replies)
            except OSError:
                break
            except (AttributeError, KeyError, TypeError) as exc:  # one odd message must not end the conversation
                _note(f"{self.ai.id}: message not understood ({type(exc).__name__})")
        _note(f"{self.ai.id} pid {proc.pid} exited with code {proc.wait()}")
        for reply in list(replies.values()):
            if not reply.done():
                reply.set_exception(AcpError(f"{self.ai.name} ended"))

    def _handle(self, proc: subprocess.Popen, msg: dict[str, Any], replies: dict[int, Future]) -> None:
        if "method" not in msg:
            reply, error = replies.get(msg.get("id")), msg.get("error")
            if reply is None or reply.done():
                return
            if error:
                data = error.get("data")
                detail = data.get("details") or data.get("message") if isinstance(data, dict) else data
                reply.set_exception(AcpError(" ".join(str(x) for x in (error.get("message"), detail) if x), error.get("code", 0)))
            else:
                reply.set_result(msg.get("result"))
        elif msg["method"] == "session/update" and not self._loading:
            self._update(proc, msg["params"]["update"])
        elif "id" in msg:
            if msg["method"] == "session/request_permission":
                self._write(proc, {"id": msg["id"], "result": {"outcome": self._permit(msg["params"])}})
            else:
                self._write(proc, {"id": msg["id"], "error": {"code": -32601, "message": "not offered by Chopper"}})

    # -- what the AI does ------------------------------------------------------

    def _merge(self, call: dict[str, Any]) -> dict[str, Any]:
        known = self._calls.setdefault(call["toolCallId"], {})
        meta = {**(known.get("_meta") or {}), **(call.get("_meta") or {})}
        known.update({k: v for k, v in call.items() if v is not None}, _meta=meta)
        return known

    def _permit(self, params: dict[str, Any]) -> dict[str, Any]:
        """Once, never "always": the next call is looked at again. Chopper's own approvals still ask the user."""
        call = self._merge({**params["toolCall"], "_meta": {**(params["toolCall"].get("_meta") or {}), **(params.get("_meta") or {})}})
        tool = self.ai.tool(call)
        if tool:
            self._show(call, tool)
        else:
            _note(f"{self.ai.id}: refused a tool that is not Chopper's (kind {call.get('kind')})")
        want = "allow_once" if tool else "reject_once"
        option = next((o["optionId"] for o in params.get("options", []) if o.get("kind") == want), None)
        return {"outcome": "selected", "optionId": option} if option else {"outcome": "cancelled"}

    def _show(self, call: dict[str, Any], tool: str) -> None:
        if call["toolCallId"] not in self._shown and tool != "a Chopper tool":
            self._shown.add(call["toolCallId"])
            self._flush()
            self.log.add("tool_call", tool=tool, data={"id": call["toolCallId"], "input": call.get("rawInput") or {}})

    def _update(self, proc: subprocess.Popen, up: dict[str, Any]) -> None:
        kind = up.get("sessionUpdate")
        if kind == "agent_message_chunk":
            if (up.get("_meta") or {}).get("reset"):  # it starts its answer again
                self._text.clear()
            if up["content"].get("type") == "text":
                self._text.append(up["content"]["text"])
        elif kind == "usage_update":
            cost = up.get("cost") or {}
            if cost.get("currency") == "USD":
                self._cost = cost.get("amount")
        elif kind in ("tool_call", "tool_call_update"):
            call = self._merge(up)
            tool, status = self.ai.tool(call), call.get("status")
            if tool:
                self._show(call, tool)
                if status in ("completed", "failed") and call["toolCallId"] in self._shown:
                    self._shown.discard(call["toolCallId"])
                    self._calls.pop(call["toolCallId"], None)
                    self.log.add("tool_result", ok=status == "completed" and _envelope_ok(_result_text(call)),
                                 data={"id": call["toolCallId"]})
            elif tool is None and status == "completed":
                self._own_tool(proc)
            elif tool is None and status == "in_progress":
                threading.Timer(agent_settings().own_tool_grace_s, self._still_running, (proc, call)).start()

    def _still_running(self, proc: subprocess.Popen, call: dict[str, Any]) -> None:
        if call.get("status") == "in_progress" and self.ai.tool(call) is None:
            self._own_tool(proc)

    def _own_tool(self, proc: subprocess.Popen) -> None:
        with self._gate:
            if proc is not self._proc:
                return
            self._proc = None
        self.log.add("notice", text=f"{self.ai.name} used a tool of its own instead of Chopper's, so Chopper stopped it. "
                                    "Chopper cannot undo what that tool did.")
        kill_tree(proc)

    def _flush(self) -> None:
        text, self._text = "".join(self._text).strip(), []
        if text:
            self.log.add("text", text=text)

    # -- the conversation --------------------------------------------------------

    def _program(self) -> str:
        command = self.ai.command()
        if not command:
            raise FileNotFoundError(f"{self.ai.name} is not installed. To install it, run: {self.ai.install}")
        return command

    def _env(self) -> dict[str, str]:
        return {**os.environ, **self.ai.env(self.ai.home), **self.extra_env}

    def _start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        command, home = self._program(), self.ai.home
        home.mkdir(parents=True, exist_ok=True)
        env = self._env()
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOGS_DIR / "agent_cli.log", "ab") as log:
            if self.ai.setup and subprocess.run([command, *self.ai.setup], cwd=home, env=env, stdin=subprocess.DEVNULL,
                                                stdout=log, stderr=log, timeout=agent_settings().start_timeout_s,
                                                creationflags=NO_WINDOW).returncode:
                raise AcpError(f"{self.ai.name} did not accept its privacy setting, so it was not started")
            self._forget()
            self._proc = proc = subprocess.Popen([command, *self.ai.args], cwd=home, env=env, stdin=subprocess.PIPE,
                                                 stdout=subprocess.PIPE, stderr=log, creationflags=NO_WINDOW)
        _note(f"{self.ai.id} started pid {proc.pid}")
        threading.Thread(target=self._read, args=(proc, self._replies), daemon=True, name="chopper-agent-reader").start()
        self._agent = self._call("initialize", {
            "protocolVersion": 1, "clientInfo": {"name": "chopper", "title": "Chopper", "version": "1"},
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}},
            agent_settings().start_timeout_s)

    def _open(self) -> str:
        """Start or continue the conversation; the instructions to put before the next message, if it has none yet."""
        self._start()
        if self._session:
            return ""
        chopper = json.loads(Path(agent_settings().mcp_config or mcp_config_file()).read_text(encoding="utf-8"))["mcpServers"][SERVER]
        params = {"cwd": str(self.ai.home), "mcpServers": [{
            "name": SERVER, "command": chopper["command"], "args": chopper.get("args", []),
            "env": server_env({**chopper.get("env", {}), **self.extra_env})}]}
        can, wait = self._agent.get("agentCapabilities") or {}, agent_settings().start_timeout_s
        if self._saved:
            try:
                if not can.get("loadSession"):
                    raise AcpError("it cannot continue a conversation")
                self._loading = True  # it tells the whole conversation again; the chat already shows it
                self._call("session/load", {**params, "sessionId": self._saved}, wait)
                self._session = self._saved
                self.log.add("notice", text=f"{self.ai.name} was started again and goes on with this conversation.")
                return ""
            except AcpError as exc:
                if exc.code == _SIGN_IN or self._proc is None or self._proc.poll() is not None:
                    raise
                self.log.add("notice", text=f"{self.ai.name} was started again and does not remember this conversation.")
            finally:
                self._loading = False
        own_place = "systemPrompt" in (can.get("sessionCapabilities") or {})
        if own_place:
            params["systemPrompt"] = {"mode": "append", "content": [{"type": "text", "text": self.system}]}
        self._session = self._saved = self._call("session/new", params, wait)["sessionId"]
        if self._session_file:
            self._session_file.write_text(self._session, encoding="utf-8")
        return "" if own_place else self.system + "\n\nThe user's message:\n"

    def _deliver(self, message: str) -> None:
        self._program()  # not installed: said at once
        self.busy = True
        self.log.add("user", text=message)
        threading.Thread(target=self._turn, args=(message,), daemon=True, name="chopper-agent-turn").start()

    def _turn(self, message: str) -> None:
        try:
            before = self._open()
            out = self._call("session/prompt", {"sessionId": self._session,
                                                "prompt": [{"type": "text", "text": before + message}]}, None)
            self._flush()
            reason = out.get("stopReason", "end_turn")
            turn = None if self._cost is None else max(self._cost - (self._counted or 0.0), 0.0)
            self._counted = self._cost
            self._turn_done(reason == "end_turn", "" if reason == "end_turn" else f"stopped early: {reason}", turn, {})
        except Exception as exc:  # the user must see why nothing came, whatever it was
            self._flush()
            self._failed(exc)
        finally:
            self.busy = False

    def _failed(self, exc: Exception) -> None:
        if isinstance(exc, AcpError) and exc.code == _SIGN_IN:
            self.log.add("error", text=f"{self.ai.name} needs you to sign in first.", data={"sign_in": True})
        else:
            died = not self._stopping and self._proc is not None and self._proc.poll() is not None  # not: stopped by the user or for a tool of its own
            self.log.add("error", text="Stopped." if self._stopping else f"{exc}. Send again to go on.", data={"crashed": True} if died else {})

    def sign_in(self) -> None:
        """The user signs in with the AI's own page or window; Chopper sees no password."""
        command = self._program()
        if self.ai.login:
            self.ai.home.mkdir(parents=True, exist_ok=True)
            subprocess.Popen([command, *self.ai.login], cwd=self.ai.home, env=self._env(),
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            self.stop()  # it reads the sign-in when it starts
            self.log.add("notice", text="Sign in in the window that opened, then send your message again.")
            return
        self.busy = True
        self.log.add("notice", text="Sign in on the page that opens in your browser.")

        def wait():
            try:
                self._start()
                self._call("authenticate", {"methodId": self.ai.auth}, agent_settings().sign_in_timeout_s)
                self.log.add("notice", text="Signed in. Send your message again.")
            except Exception as exc:
                self.log.add("error", text=f"Not signed in: {exc}", data={"sign_in": True})
            finally:
                self.busy = False
        threading.Thread(target=wait, daemon=True, name="chopper-agent-sign-in").start()

    def events(self, since: int) -> list[AgentEvent]:
        return self.log.since(since)

    def stop(self) -> None:
        """Close stdin so the AI and its MCP server end their sessions; kill the tree if it hangs."""
        self._drop_question()
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        self._stopping = True
        try:
            if self._session and self.busy:
                self._write(proc, {"method": "session/cancel", "params": {"sessionId": self._session}})
            proc.stdin.close()
            proc.wait(timeout=agent_settings().stop_wait_s)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            kill_tree(proc)
        self._proc = None


def _result_text(call: dict[str, Any]) -> str:
    """A Chopper result as text: in the call's content, or in the raw MCP result."""
    content = [c.get("content") or {} for c in call.get("content") or []]
    raw = call.get("rawOutput")
    if not content and isinstance(raw, dict):
        content = (raw.get("result") or raw).get("content") or []
    return "".join(c.get("text", "") for c in content if isinstance(c, dict))
