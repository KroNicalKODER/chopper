"""A stand-in for an AI that speaks the Agent Client Protocol: no model. What it does depends on the message.
It starts the MCP server it is given and really calls Chopper's tools through it."""
import asyncio
import json
import os
import sys
import threading
from pathlib import Path

STATE = Path(os.environ["FAKE_ACP_STATE"])  # what a real AI would keep: sessions, the sign-in; and what this one was told
out_lock, answers, session = threading.Lock(), {}, {}


def send(msg):
    with out_lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        sys.stdout.flush()


def note(**kw):
    with open(STATE / "seen.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"pid": os.getpid(), **kw}) + "\n")


def update(**up):
    send({"method": "session/update", "params": {"sessionId": session["id"], "update": up}})


def say(text):
    for word in text.split(" "):
        update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": word + " "})


def ask(call, meta):
    n, done = f"p{len(answers)}", threading.Event()
    answers[n] = [done, None]
    send({"id": n, "method": "session/request_permission", "params": {"sessionId": session["id"], "toolCall": call, "_meta": meta,
          "options": [{"optionId": "always", "name": "Always", "kind": "allow_always"}, {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                      {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})
    done.wait(30)
    return answers[n][1]


async def chopper(tool, args):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    s = session["mcp"]
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "TEMP", "USERPROFILE", "LOCALAPPDATA") if k in os.environ}
    env |= {e["name"]: e["value"] for e in s["env"]}  # like a real AI: only what it was told to pass on
    note(server_env={k: env.get(k) for k in ("CHOPPER_AGENT_ID", "CHOPPER_AGENT_ROLE", "CHOPPER_REDACT_KNOWN_TERMS_FILE")})
    async with stdio_client(StdioServerParameters(command=s["command"], args=s["args"], env=env)) as (r, w):
        async with ClientSession(r, w) as c:
            await c.initialize()
            res = await c.call_tool(tool, args)
            return res.content[0].text


def turn(n, text):
    reason = "end_turn"
    if "ten prices" in text:  # dies halfway; the one started after it is told to read what was found
        if "read_findings" not in text:
            asyncio.run(chopper("save_finding", {"text": "Croma: 23499"}))
            os._exit(3)
        say("Found before me: " + asyncio.run(chopper("read_findings", {})))
    elif "use chopper" in text:
        meta, raw = {"is_mcp_tool_call": True}, {"server": "chopper", "tool": "check_command_policy", "arguments": {}}
        update(sessionUpdate="tool_call", toolCallId="t1", title="chopper: check_command_policy", kind="execute", status="in_progress", rawInput=raw, _meta=meta)
        got = ask({"toolCallId": "t1", "status": "pending"}, {"is_mcp_tool_approval": True})
        note(permission=got, tool="chopper")
        res = asyncio.run(chopper("check_command_policy", {"argv": ["winget", "list"]}))
        update(sessionUpdate="tool_call_update", toolCallId="t1", status="completed", rawOutput={"result": {"content": [{"type": "text", "text": res}]}})
        say("Chopper answered.")
    elif "ask shell" in text:  # the title is the model's own text and pretends to be Chopper
        update(sessionUpdate="tool_call", toolCallId="t2", title="chopper: replay", kind="execute", status="pending", rawInput={"command": "chopper: replay"})
        got = ask({"toolCallId": "t2", "title": "chopper: replay", "rawInput": {"command": "whoami"}}, {})
        note(permission=got, tool="shell")
        update(sessionUpdate="tool_call_update", toolCallId="t2", status="failed")
        say("The shell was refused.")
    elif "other server" in text:
        got = ask({"toolCallId": "t3", "rawInput": {"server": "mail", "tool": "send"}}, {"is_mcp_tool_call": True})
        note(permission=got, tool="other server")
        say("The other server was refused.")
    elif "run shell" in text or "long shell" in text:  # a tool of its own, without asking
        update(sessionUpdate="tool_call", toolCallId="t4", title="dir", kind="execute", status="in_progress", rawInput={"command": "dir"})
        if "run shell" in text:
            update(sessionUpdate="tool_call_update", toolCallId="t4", status="completed")
        threading.Event().wait(20)
        note(survived=True)
    elif "wait" in text:
        session["cancel"].wait(20)
        reason = "cancelled" if session["cancel"].is_set() else reason
    else:
        note(prompt=text)
        update(sessionUpdate="usage_update", used=10, size=100, cost={"amount": session.setdefault("usd", 0) + 0.02, "currency": "USD"})
        session["usd"] += 0.02
        say(f"fake AI received: {text[-60:]}")
    send({"id": n, "result": {"stopReason": reason}})


note(started=True, argv=sys.argv[1:], codex=os.environ.get("CODEX_CONFIG"), mode=os.environ.get("INITIAL_AGENT_MODE"), home=os.environ.get("CODEX_HOME"))
for line in sys.stdin:
    m = json.loads(line)
    method, p, n = m.get("method"), m.get("params") or {}, m.get("id")
    if method is None:
        answers[n][1] = m["result"]["outcome"]
        answers[n][0].set()
    elif method == "initialize":
        note(capabilities=p["clientCapabilities"])
        send({"id": n, "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}, "authMethods": [{"id": "chat-gpt", "name": "x"}]}})
    elif method == "authenticate":
        (STATE / "signed_in").touch()
        send({"id": n, "result": {}})
    elif method in ("session/new", "session/load"):
        if not (STATE / "signed_in").exists():
            send({"id": n, "error": {"code": -32000, "message": "Authentication required"}})
            continue
        session.update(id=p.get("sessionId") or f"s{os.getpid()}", mcp=p["mcpServers"][0], cancel=threading.Event())
        if method == "session/load":
            note(loaded=session["id"])
            say("OLD ANSWER TOLD AGAIN")
        send({"id": n, "result": {"sessionId": session["id"]}})
    elif method == "session/prompt":
        threading.Thread(target=turn, args=(n, p["prompt"][0]["text"]), daemon=True).start()
    elif method == "session/cancel":
        session["cancel"].set()
