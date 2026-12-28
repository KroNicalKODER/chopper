# TODO

- [ ] Self-hosted SearXNG for `web_search` (user decision 2026-10-31: later). Run SearXNG in WSL `Chopper-Ubuntu`, bound to localhost, and add it as the first engine in `CHOPPER_SEARCH_ORDER` using its JSON output; needs the user's OK for the install. Today's keyless chain (Bing, Google, Yandex, Brave, Mojeek, DuckDuckGo HTML) only has Bing answering a headless browser.
- [ ] OS-neutral desktop contract (reviewed 2026-10-27). Existing contracts: result envelope, discovery (`Target`, `TreeSource`, `DiscoverySurface`), `ChopStore`, worker JSONL protocol (`surfaces/desktop/protocol.py`). Gaps:
  - [ ] `DesktopBackend` Protocol (start/end/list sessions, call op, capabilities); wrap today's code as `Win32Backend`; `tools_desktop` picks the backend by OS via config instead of importing `surfaces.desktop.session` directly (that import stops the server starting on Linux).
  - [ ] Neutral window id in `DesktopTarget` and query keys (`hwnd` kept as alias); `automation_id` is UIA-specific.
  - [ ] Typed per-op params (pydantic) instead of a raw `dict`.
  - [ ] Per-backend capability reporting replacing the hard-coded Windows (app, control class) proven list.
  - [ ] Protocols for browser actions, terminal actions and the agent adapter (tasks.md "Define stable surface adapter interfaces").
  - [ ] `pywin32` / `pywinauto` behind `sys_platform == "win32"` markers in `requirements.txt` and `pyproject.toml`.
- [ ] Linux desktop backend behind the shared desktop tool contract: Xvfb + XTEST (xdotool) + AT-SPI in WSL distro `Chopper-Ubuntu`. Probe evidence: `chopper/probes/linux_input_probe.py` (3/3, 2026-10-24). Needs a typed desktop backend contract, per-backend capability reporting, and trajectories recording which OS backend they ran on. Candidate seam: a Linux worker speaking the same JSONL protocol.
