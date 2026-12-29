# Chopper

Chopper gives an AI agent a browser and a terminal over MCP, and on Windows desktop apps too. A job that worked is saved as a
**Chop** and replays later without any AI. When a page or app has changed and a Chop breaks, Chopper stops, the agent proposes a
repair, and the repair is tested before it is saved.

| | Windows 11 | macOS, Linux |
|---|---|---|
| Browser, terminal, Chops, approvals | yes | experimental |
| Desktop apps on a hidden desktop | yes | not yet |

## Install

```
pip install chopper-mcp
```

Python 3.11 or newer. Then add it to your agent's MCP settings:

```json
{ "mcpServers": { "chopper": { "command": "chopper-mcp" } } }
```

Your agent must find the command: if it does not, give the full path (`where chopper-mcp` on Windows, `which chopper-mcp` elsewhere).

On the first start Chopper downloads its privacy model (about 400 MB, once) and, if Google Chrome is not installed, Chromium. Until the
model is there the tools answer "still getting ready". On Linux, Chromium may need system
packages; Chopper then names the command to run once. Without a screen (a server) the browser runs without a window.

## Approve in the Chopper app

Buttons that send, buy, post or delete, installers and risky commands wait for you. `chopper-app` opens the app in your browser: approve
there, watch the browser windows, replay Chops. It also opens by itself when your agent needs you.

## Know the limits

Personal details are masked before the agent sees text, but some names slip through, and pictures of a page are not masked. Passwords
live in an encrypted vault (Windows) or in your system's password store (Keychain, Secret Service). Chopper sends no telemetry.

Source, guide and Windows installer: https://github.com/KroNicalKODER/chopper
