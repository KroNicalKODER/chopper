# Browser surface

Python Playwright (`playwright==1.64.1`), driven in-process by Chopper. The agent
reaches the browser only through Chopper's MCP tools; Playwright MCP (npx) is no
longer used.

- `snapshot.py`: parses `page.aria_snapshot(mode="ai", boxes=True)` into discovery
  Nodes (a `TreeSource`). Refs are Playwright's own (`e8`, `f1e3`).
- `surface.py`: `BrowserDiscovery` (the `DiscoverySurface` for `find_elements` /
  `find_near` / `get_ui_tree`) and the actions `navigate`, `click`, `type_text`,
  `press_key`, `close`. Actions re-check the ref's role + name on a fresh snapshot,
  act through the `aria-ref=<ref>` locator, and return url/title/changed only.
- Config: `BrowserSettings` in `core/settings.py` (`CHOPPER_BROWSER_*`). Default
  channel is installed Edge; set `CHOPPER_BROWSER_CHANNEL=` and run
  `python -m playwright install chromium` for bundled Chromium.

The browser runs headless as a normal process on the user's desktop, not on a
Chopper named desktop, so a browser to desktop flow hands off through disk:
downloads are saved to `artifacts/downloads`, `wait_for_file` confirms them, then a
desktop session or `run_command` takes over.
