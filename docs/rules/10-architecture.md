# Architecture constraints

- Treat desktop, browser, and terminal as first-class execution surfaces in Chopper.
- Keep the agent/reasoning host outside the Chopper core behind a replaceable adapter.
- Keep execution contracts independent of MCP transport where practical.
- Use structured request/result/error objects. Include run/step IDs, duration, and evidence references where relevant.
- Verify postconditions after actions; a successful tool call is not proof the intended state changed.
- Browser automation uses in-process Python Playwright behind Chopper's tools; do not register Playwright MCP for the agent (full unredacted snapshots would reach the model; design.md, 2026-10-24).
- The trajectory engine must not depend on any agent host's data structures.
- One package for every OS (`chopper-mcp`, 2026-12-29): code outside `surfaces/desktop/` never imports a Windows library at load time; it takes `sessions` and `AVAILABLE`
  from `surfaces/desktop` and OS differences from `core/osys.py`. Where a surface has no backend its tools are not registered and the playbook does not mention them.
- Keep UIA pattern operations separate from physical input injection.
- Do not claim the Win32 named desktop is a security sandbox.
- Never present unverified capabilities as implemented.
