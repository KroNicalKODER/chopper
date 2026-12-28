# Chopper

Chopper lets an AI agent work on your Windows PC, in desktop apps, a browser and the terminal, without taking over your
screen. A job that worked is saved as a **Chop** and replays later without any AI. When an app has changed and a Chop
breaks, Chopper stops, the agent proposes a repair, and the repair is tested before it is saved.

- **You stay in control.** Buttons that send, buy, post or delete, installers and risky commands wait for your Approve in the Chopper app.
- **Your data stays here.** Names, addresses and other personal details are masked before the agent sees text. Passwords live in an
  encrypted vault, and the agent only sees their names. Chopper itself sends no telemetry.
- **Bring your own agent.** Chopper has no AI of its own.

Know the limits before you rely on it: masking misses some names, pictures of the screen are not masked, and a hidden desktop is not a
security sandbox. Details: [docs/rules/20-security.md](docs/rules/20-security.md).

## Status

Early version, Windows only; Linux is planned. Chats with Claude Code are tested. Codex, Gemini and Kiro can be picked in the app but have not been
run for real yet. The Chrome extension comes with the app and is loaded by hand until the Chrome Web Store has it.

## Install

Follow the [setup page](https://kronicalkoder.github.io/chopper/): the app, your AI and the Chrome extension, step by step. The installer is under
[Releases](https://github.com/KroNicalKODER/chopper/releases/latest). It needs no admin rights and is not signed, so Windows may warn about it.

## Set it up from the source

You need Windows 11 and Python 3.11 or newer (developed on 3.13). In PowerShell:

```powershell
cd chopper
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-deps
.\.venv\Scripts\python.exe -m spacy download en_core_web_lg   # hides personal data, about 400 MB
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m chopper                         # opens the app in your browser
```

## Connect your own agent (MCP)

In the Chopper app, open **Agents** and click **Connect another agent**: it shows the text to copy for your agent, with the right folder filled in. Any
agent that can start an MCP server over stdio should work. Most take settings in this form:

```json
{
  "mcpServers": {
    "chopper": {
      "command": "C:\\path\\to\\chopper\\.venv\\Scripts\\python.exe",
      "args": ["-m", "chopper.mcp.server"],
      "env": { "PYTHONUTF8": "1" }
    }
  }
}
```

Keep the Chopper app open: that is where you approve things.

## More

- [Using Chopper](docs/GUIDE.md)
- [How it is built, and what has been tested](chopper/README.md)
- [Test: the RPA Challenge](docs/benchmarks/rpa-challenge.md), 70 of 70 fields right in 4 of 4 runs, replayed without AI
- [Privacy](PRIVACY.md)
- [Contributing](CONTRIBUTING.md)

## Licence

[Apache License 2.0](LICENSE).
