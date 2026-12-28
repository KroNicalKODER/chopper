# Chopper product truth

Chopper is a fully-fledged cross-OS automation application, not merely an MCP server and not an agent host. Windows, Linux and later other OSes are backends under one product; each surface keeps one contract with a backend per OS, and each backend reports which capabilities it has actually verified.

It combines:
- Desktop automation through Chopper's desktop automation capability/MCP (Windows: named desktop + UIA, in the engine; Linux: Xvfb + XTEST + AT-SPI, probe-verified only, not yet in the engine).
- Browser automation through in-process Python Playwright, reached only through Chopper's tools.
- Terminal/CLI automation.
- Recording, replaying, verifying, repairing, and versioning automation trajectories.
- A dedicated security dialog for runtime credential entry and user approvals.

Chopper has no agent of its own. The external agent/reasoning host is an agent CLI today (Kiro was the first). Keep an adapter boundary so another host or a future open-source agent/local-LLM fork can replace it. Do not implement that future agent now.

Decided 2026-10-31: Chopper is a standalone app (`python -m chopper`: the Chopper app with screens, runs, versions, terminal and a chat pane). It may **host** an external agent inside its UI through the `AgentAdapter` (an agent CLI, headless, today). The hosted agent stays external: its own process, reaching Chopper only through the same MCP tools, with only Chopper's tools enabled. Writing Chopper's own agent or forking one is still out of scope. Any agent host can still connect to Chopper's MCP server from outside.

Decided 2026-12-25: the user picks the AI per chat (default agent CLI, OpenAI Codex, Google Gemini, Kiro). The added ones share one adapter for the
Agent Client Protocol (`agent/acp_agent.py`); each is one entry in `agent/catalog.py`. Google Antigravity is left out on purpose: its terms, as quoted in
Google's forum, do not allow another program to steer it on a personal plan.

A recorded trajectory should normally replay deterministically without model calls. If a step fails, capture evidence, stop safely, ask the external agent to diagnose/propose a repair when needed, validate the repair, and persist it as a new version only after its postconditions pass. The next run should use the latest verified version.

The first demo task is undecided. Candidate examples are using a logged-in online AI site (submit a prompt and return its response) or installing Python through a terminal workflow. Do not decide implicitly.
