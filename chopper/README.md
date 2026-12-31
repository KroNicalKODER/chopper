# Chopper engine + MCP server

Using Chopper (commands, the Chopper app, data, privacy): see `docs/GUIDE.md`. This file documents the engine.

Engine and MCP server for Chopper's desktop, browser and terminal surfaces. The
browser is Python Playwright driven in-process; the agent reaches it only through
Chopper's tools (Playwright MCP / npx is no longer used). The Phase 0/1 PoC folders
are left untouched; their proven call sequences were ported here unchanged.

## Layout

```
src/chopper/
  core/                     result envelope, error codes, paths, settings, logging,
                            eventlog, redaction/, discovery/ (find_elements engine)
  surfaces/desktop/
    winapi/                 CreateDesktopW, CreateProcess+lpDesktop, PrintWindow,
                            WM_CHAR/WM_SETTEXT/WM_GETTEXT, MSAA default action
    session.py              session registry: named desktop + worker process
    client.py               request/response with per-request timeouts
    ipc.py / protocol.py    newline-delimited JSON, op names, protocol version
    worker/                 runs on the target desktop; verifies it, then serves ops
  surfaces/terminal/        argv runner, command risk policy, wait_for_file
  surfaces/browser/         in-process Python Playwright: aria-snapshot TreeSource,
                            ref-based actions, download handler (see its README)
  db/                       Chop DB + vault models, Alembic migrations, ChopStore
  mcp/                      MCPServer over stdio, PLAYBOOK.md for agents
  viewer/                   live MJPEG viewer of hidden desktops
```

Artifacts go to `../artifacts/<run_id>/`, downloads to `../artifacts/downloads/`,
server logs to `../logs/`.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-deps
```

The `chopper` server is registered for the agent host in the workspace root `.mcp.json`
(read-only tools are auto-approved in `.claude/settings.json`). Other MCP hosts can
copy the same entry; adjust the venv path if the repo lives elsewhere. Do not register `@playwright/mcp` alongside it: its full, unredacted snapshots
would reach the model.

## One package for every OS (2026-12-29)

`chopper-mcp` (pip; `pyproject.toml`, `PYPI.md` is its page) starts the MCP server, `chopper-app` the Chopper app. Browser, terminal, Chops and the app have no
Windows-only code at load time; `surfaces/desktop` is Windows only. Elsewhere its tools are not registered, the playbook leaves them out, and a Chop or
pack that needs them is refused before anything runs. OS differences live in `core/osys.py`, the vault's key store in `core/secretstore.py`.
A pip copy keeps its data in the user's own folder, like an installed one (`core/paths.py`). Checks: `probes/verify_any_system.py`
(runs on every system; passed on Windows, Ubuntu 24.04 and macOS 26), `probes/verify_split.py` (simulated).

## Installer (B20)

`.\.venv\Scripts\python.exe installer\build.py` makes `../artifacts/installer/ChopperSetup-<version>.exe` (version from
`pyproject.toml`): an embedded Python with Chopper and only the packages it needs, wrapped by Inno Setup
(`installer/chopper.iss`; `CHOPPER_ISCC` points at its compiler). An installed copy is recognised by the missing
`pyproject.toml` (`core/paths.py`): data, logs and artifacts go to `%LOCALAPPDATA%\Chopper` (`CHOPPER_HOME`), and
`core/first_run.py` downloads the hash-checked redaction model into `chopper-models/` (redaction refuses to return anything
until it is there). A release gets it as `ChopperSetup.exe`, the name the setup page's button uses. `python -m chopper --quit` ends that copy only. Check: `probes/verify_installer.py`.

## Tools

Desktop: `start_session`, `end_session`, `list_sessions`, `launch_app`,
`list_windows`, `get_ui_tree`, `screenshot`, `set_value`, `invoke`,
`wait_for_element`, `close_window`, plus three readback-verified,
message/pattern-based (not physical input) tools:

- `post_text`: PostMessage `WM_CHAR` per UTF-16 unit into the element's own
  HWND, verified by text readback. Printable text only (newline/tab rejected).
- `post_stroke`: posts `WM_LBUTTONDOWN`/`WM_MOUSEMOVE`/`WM_LBUTTONUP` along `points` (element client
  coords) to the element's own HWND, verified by a `PrintWindow` pixel diff. Verified only on the test
  app's canvas; modern Paint ignores posted mouse messages.
- `set_control_text`: `WM_SETTEXT` on a classic Edit/RichEdit, exact
  `WM_GETTEXT` readback. Distinct from `set_value` (UIA ValuePattern).
- `toggle_control`: UIA TogglePattern with ToggleState readback, optional
  `expect_state`.

`invoke` takes an opt-in `msaa_fallback` (default false): only when the element
has no InvokePattern, it calls MSAA `accDoDefaultAction` on the element's own
HWND. `resolved_by` ends with `+uia_invoke_pattern` or `+msaa_default_action`.

Physical input, approved `isolated=false` sessions only: `click`, `type_keys`
(refused with UNPROVEN on a named desktop; verified on charmap only).

Discovery (every surface, takes `target`): `find_elements`, `find_near`, `get_ui_tree`.

Browser: `browser_navigate` (http/https only), `browser_click`, `browser_type`
(readback-verified, optional submit), `browser_select_option(ref, value)` (native `<select>`, by visible label or value,
read back; a custom div dropdown is refused), `browser_check(ref, checked)` (checkbox/radio/switch, read back, no click when
already in that state, an "I agree"-type box needs approval like a click), `browser_press_key`, `browser_close`, `web_search(query)` (keyless engine chain from `CHOPPER_SEARCH_ORDER`,
a bot-checked engine is skipped, never bypassed; redacted title/url/snippet) and `wikipedia(query)` (Wikipedia's free API). None
return page content; they return url/title/changed. `browser_read_text(ref, max_chars)` is the one
exception: the redacted visible text of one element, at most `CHOPPER_BROWSER_READ_MAX_CHARS`
(4000) per call, longer text is read in pages with `offset` (`data.next_offset`); the whole text is redacted before paging, so a page edge never splits a name or a placeholder; a replay returns it in the step report.

Terminal: `run_command`, `check_command_policy`, `wait_for_file`,
`cancel_running_commands`.

Chops (record and replay, `trajectory/`): `record_start`, `record_stop`, `record_cancel`,
`replay`, `replay_many`, `cancel_replay`, `list_chops`, `rollback_chop`. While recording, every successful
action call becomes a step; sessions, windows and refs are stored as markers and re-found on
replay (`docs/DB.md` D17). Replay makes no model calls, re-runs each tool's own check, stops at
the first failure with a bundle in `artifacts/replay_<run_id>/failure.json`, and ends the
sessions and browser it opened. Check: `probes/verify_record_replay.py`.

Test app (B8, `python -m chopper.testapp [--config form.json]`): a native Win32 order form (two
labelled edits, a checkbox, a submit button, a status label) and a drawing canvas (`ChopperCanvas`,
draws posted mouse strokes, counts them in a `Strokes: n` label). Labels and positions come from
`testapp/form.json`; `"chaos": true` applies `chaos_changes` (renames "Customer name" to "Full name",
renames and moves the submit button) to break a recorded Chop on purpose. `testapp/canvas.json` is a canvas-only
layout for drawing (demo 9, `probes/verify_drawing.py`). Native controls, not Tk:
Tk 8.6 widgets are invisible to UIA. Check: `probes/verify_test_app.py`.

Params (D22): `record_start(slug, title, params={"msg": "example"})` stores every tool argument equal to an
example value as `{"$param": "msg"}`; `replay(slug, params={"msg": ...})` must supply exactly those names
(missing/unknown refused before anything runs) and the values land in `run.params`. `cancel_replay` stops
the run before its next step and cleans up. Check: `probes/verify_replay_lifecycle.py`.
An input whose example is exactly a button's, tab's or box's name also picks which one is pressed (D40, `probes/verify_browser_forms.py`).

Clicks in a minimized window take about 0.3 s instead of 2 s (2026-12-27, `probes/verify_quick_click.py`): Chopper looks itself whether the
element is enabled, still and not covered; when that is not certain, Playwright's slower check decides.

The Run form (2026-12-30): the Chops view has a **Run** button per Chop with a box for each of its inputs, **Add row** for several runs, and Stop. It needs no agent: the app starts
`python -m chopper.mcp.run_rows`, which uses the same code as `replay_many`; sending steps still wait for the user's Approve. At most `CHOPPER_REPLAY_FORM_MAX_ROWS` (50) rows.

Parallel runs (B6, D24): `replay_many(runs=[{slug, params}])` replays up to `CHOPPER_REPLAY_MAX_PARALLEL` (4) Chops at
once, each on its own hidden desktop; the same slug may repeat with different params. Cancel and the repair hold are per
run (`cancel_replay(run_id)`; it also drops a held run). Every run gets its own page (`r<tag>-<name>`), so browser Chops run in
parallel too: a batch's pages are tabs of one put-away window (B27). A browser run that waits for Approve gives its place to the next one, at most
`CHOPPER_REPLAY_MAX_WAITING` (20) open at once; a finished run's tab closes, a failed or unsent one stays. Check: `probes/verify_batch_tabs.py`. A Chrome that does not answer at once is waited for (`CHOPPER_BROWSER_ANSWER_TIMEOUT_S`, 15), never replaced: `probes/verify_busy_chrome.py`. What everyday websites do to a browser (empty pages, refusals, read-only and moving search boxes, names inside links, a crashed tab): `probes/verify_shop_traps.py`; 20 real ones, look only: `probes/bench_practice_sites.py --real`. Worker launches are serialized (inheritable pipe handles). Check: `probes/verify_parallel_runs.py`.

After every change to finding or pressing: `probes/exam.py` (about a minute, offline) asks the same questions about frozen copies of real pages in `data/exam/` and fails if a number got worse than its mark.

Repair (`trajectory/repair.py`, `docs/DB.md` D18): `repair_request(run_id)` returns the failed step,
candidates, bundle (tree size, `find_near` of the last good element, desktop screenshot) and the steps;
`repair_apply(run_id, proposal)` rejects permission-expanding changes, replays the patched draft and
promotes it to verified only if every step passes. Check: `probes/verify_repair.py`.
A failed run stays open for `CHOPPER_REPAIR_HOLD_S` (default 300) so the repair continues it from the failed step
instead of re-running earlier steps; a state-hash guard falls back to a full replay that needs `user_approved`
when anything in the held run changed (D19, D20).

Every tool returns `{ok, data, error, evidence, evidence_level, resolved_by,
duration_ms, run_id, step_id}`.

Store apps such as Calculator are started by Windows on the user's live desktop, never on a hidden one: `launch_app`
notices the escape after a hand-off, closes that window, returns `live_screen_needed` and remembers the app
(`data/app_launch.json`), so the next launch is refused at once (B21, `probes/verify_app_launch.py`).

An approve task for a guarded browser or desktop action lapses (state `lapsed`, nothing runs, `audit_event`
`user_lapsed`) when the page address or any field value/state in that window changed between the ask and the user's
Approve; clocks and other plain text do not count; after Review in browser the user's Approve is not checked; the Chopper app shows "Not done: the screen changed" with
OK in place of the card for `CHOPPER_TASKS_LAPSED_NOTICE_S` (default 600 s) (B22,
DB.md D33, `probes/verify_approval_lapse.py`).

A step that may or may not have happened is never re-run without the user (B23, DB.md D34): replay writes each
step's start first; a run whose process died inside a sending step, or whose sending step timed out, leaves it
`uncertain`, and the next replay of that Chop waits for an approve task naming it (Approve runs and clears it, Reject
runs nothing). `probes/verify_uncertain_steps.py`.

A live-screen session (`start_session(isolated=false, reason=...)`, opened on the user's Approve) shows a banner at
the top of every monitor. The user's own mouse or keyboard (not Chopper's injected input) pauses it: read-only calls
still work, the next acting call becomes one "Continue?" approve task per pause (Approve resumes and does it, Reject stops). The
banner names the keys: Ctrl+Shift+Space continues once they are let go (real key presses only, kept from other apps). Esc
twice within 1 s stops it for good (`CHOPPER_SCREENS_LIVE_ESC_WINDOW_S`); input in the first 2 s after a start or
resume is ignored (`CHOPPER_SCREENS_LIVE_QUIET_S`). Code: `surfaces/desktop/worker/live_guard.py`
(`probes/verify_live_screen.py`, needs the user).

`run_command` and `launch_app` share one command policy (`surfaces/terminal/policy.py`). Steps hand things on by name (`trajectory/contract.py`, DB.md D45): `run_command(data=..., keep_as=..., repeatable=...)` and `{{run:folder}}`; a Chop with such a command runs side by side only once Chopper has proven it. Check: `probes/verify_step_contract.py`.
Flagged commands and installer launches wait for the user's Approve in the Chopper app (an approve task with the
command, risk and rules; audited as `user_approved`/`user_rejected`, DB.md D31). Installers are detected by name, `.msi`/`.msix`/`.appx` extension,
version-info strings, or a bounded read-only byte scan for Inno/NSIS/InstallShield/WiX/
Squirrel markers. A `requireAdministrator` manifest adds a high-risk elevation finding.
The file is never executed.
Read-only forms run without approval, matched on the whole leading argv (no shell, nothing chained):
`winget list|search|show|--version`, `netsh winhttp show proxy`, `netsh advfirewall show ...` (2026-12-14).

Known terms (D25): strings the agent passes to any tool, and the hosted agent's user chat lines, are not NER-masked in
results or recorded steps (vault values and secrets still are; `CHOPPER_REDACT_KNOWN_TERMS=false` turns it off).
`probes/verify_known_terms.py` 13/13 x3.

Redaction leaves engine-generated values alone so results stay replayable: the keys in
`CHOPPER_REDACT_STRUCTURAL_KEYS` (session/run ids, desktop, class names, control types,
automation ids, resolved_by, evidence_level, ...), file names, Chopper run folders,
keyboard shortcuts, and signed HRESULT codes. Free text (titles, names, values, stdout,
messages, argv) is still redacted. Check it with `probes/redaction_eval.py`.

### Vault (B9, 2026-12-14)

The Chopper app's **Vault** view saves the user's values (personal info, or passwords as `credential`) encrypted (DPAPI on Windows,
the system's password store elsewhere) in `data/vault.db` (`db/vault_store.py`; `/api/vault` lists keys only, set/delete need the X-Chopper header). Agents call
`list_vault_keys` and put `{{vault:<key>}}` in a text argument; the redactor resolves it in process, masks the value in
every result (credentials as `{{SECRET_n}}`) and reloads the vault when it changes. Recorded steps keep the reference, so a
replay works in any process. Check: `probes/verify_vault.py`.

### Task packs (2026-12-13)

`list_packs`, `open_pack`, `run_pack`, `continue_pack` (`mcp/tools_packs.py`, `packs/engine.py`). A pack is a YAML file
(`packs/builtin/<name>/pack.yaml`; extra folders in `CHOPPER_PACKS_DIRS`, which win over built-ins): inputs, sources to
check first in order, preferred and avoided tools, `approve_words` added to the guardrails while it is open (tightens
only), a short playbook, and an optional flow. Flow steps: `chop` (replay with templated params, no model calls),
`ask` (a typed question: only its `give` values reach the agent, the answer must match `want`; cached per pack, D29),
`foreach` over a list, `when` (`value` template plus one of `equals`, `not_equals`, `contains`, `empty`; runs its `do`).
Templates: `{inputs.x}`, `{answers.<id>.<field>}`, `{item}` / `{<as>.field}`, `{last.text}` (the last text the previous
Chop read). A failed Chop pauses the run (`continue_pack` retry or stop). Runs are journaled in `logs/packs/` and survive a
server restart: `continue_pack` rebuilds them without replaying finished Chops (D29). Built-in packs: `job-apply`, `shopping`, `draw`, `onboarding` (sources and playbooks, no flows
yet: their Chops are not recorded). Check: `probes/verify_packs.py`. The Chopper app (2026-12-14): `GET /api/packs` and a
Packs rail view (pick a pack, fill its inputs, Start sends the request to the current chat agent;
`probes/verify_agent_chat.py`).

## Finding elements

`find_elements(session_id, hwnd, keywords, page=1)` searches the window's whole UIA tree
breadth-first, including virtualized list items, and returns up to 5 matches per keyword:
`ref`, path from the window root, supported actions and a score (100 = exact name). Keywords
with no match are omitted. Page 1 stops early once every keyword has 3 exact, actionable
matches; `more` lists keywords that have another page. The search runs on real values; only
the returned matches are redacted. `find_near(ref)` lists siblings, children, parent and
on-screen neighbours of a ref. Every query-taking tool accepts `{"ref": ...}`; refs are
re-walked live and checked by name and control type before acting. `get_ui_tree` returns
`node_count` and `changed`; `debug=true` adds a capped outline. Config:
`CHOPPER_FIND_PAGE_SIZE/PERFECT_STOP/MAX_NODES/TIMEOUT_S/VIRTUAL_CAP/PATH_TAIL/NEAR_LIMIT`,
`CHOPPER_TREE_OUTLINE_MAX_DEPTH/MAX_NODES`. Check: `probes/verify_find_elements.py`.

Verified on File Explorer (hidden desktop): 145-node tree searched in 0.2 s; "downloads"
found the navigation-pane entry; `select_item` on its ref navigated to Downloads (title
check passed, `get_ui_tree` reported `changed: true`, 365 nodes); scrolled-out files in
Downloads were found by name through ItemContainerPattern.

## Privacy: no telemetry

`core/privacy.py` runs on `import chopper`, before any SDK loads, and forces every opt-out it knows; child processes
inherit them: the hosted agent CLI (`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`, `DISABLE_TELEMETRY`, `DISABLE_ERROR_REPORTING`,
`DISABLE_AUTOUPDATER`, ...), Hugging Face (`HF_HUB_DISABLE_TELEMETRY`, `HF_HUB_OFFLINE`), OpenTelemetry
(`OTEL_SDK_DISABLED`, exporters `none`) and `DO_NOT_TRACK`. Chopper's browser adds `--disable-domain-reliability`,
`--disable-crash-reporter`, `--no-pings` to Playwright's defaults and resolves Edge's own services and telemetry hosts as
not found when Edge is used. Chopper's browser is Playwright's open-source Chromium
(`playwright install chromium`): measured silent, nothing but DNS in 30 s idle (`probes/verify_no_telemetry.py`, 5/5 x3).
With `CHOPPER_BROWSER_CHANNEL=msedge` the switches and `CHOPPER_BROWSER_EDGE_BLOCK_HOSTS` cut Edge from 11 idle connections
to 1, an Office 365 connection from Edge's main process outside Chromium's network stack that no switch reaches. Not blocked: the hosted agent's model calls (that
is the agent), DNS to the system resolver, and an agent you run yourself outside Chopper (set the same env vars in
its settings).

## Demo mode

`.\.venv\Scripts\python.exe -m chopper.demo [--no-open]` starts every take of "Run, break, heal" from the same state:
a fresh DB and test-app config under `data/demo/` (`CHOPPER_DEMO_DIR`), the `order-form` Chop recorded with a `name`
param (the seed refuses to finish if a recorded step holds a redaction placeholder: those only resolve in the seeding
process), and the Chopper app with a demo bar: **Run N rows** (asks the hosted agent for one `replay_many`; rows from
`CHOPPER_DEMO_ROWS`) and a **Chaos** toggle (renames "Customer name"). Check: `probes/verify_demo.py`.

## The app and the hosted agent (B18)

```powershell
.\.venv\Scripts\python.exe -m chopper   # the Chopper app on http://127.0.0.1:8765/, opens the browser
```

The Chopper app has an **Agent** chat pane. The agent is an agent CLI running headless
(`agent/cli_agent.py`, stream-json in and out), one process per chat,
with Chopper's MCP tools only (`--strict-mcp-config --tools "" --allowedTools mcp__chopper__*`) and a neutral working
directory (`data/agent`). Its MCP server is its own child, so hidden desktops and held runs last for the conversation.
Failed runs get an "Ask agent to repair" button. Screens: click one to make it the big view, the others become thumbnails beside it. Config: `CHOPPER_AGENT_ADAPTER` (`agent-cli`, `stub`, or `codex`, `gemini`, `kiro` from `agent/catalog.py`: spoken to over the Agent Client Protocol, `agent/acp_agent.py`; `CHOPPER_AGENT_COMMANDS` = JSON of id to program when one is not on PATH; verified with a stand-in only, `probes/verify_other_ais.py`),
`CHOPPER_AGENT_CLI` (default: found on PATH, else the VS Code extension's bundled binary), `CHOPPER_AGENT_MODEL`,
`CHOPPER_AGENT_ALLOWED_TOOLS`, `CHOPPER_AGENT_MCP_CONFIG`. Chat POSTs need `X-Chopper: 1` and JSON, and every request
needs a `127.0.0.1`/`localhost` Host header (no cross-site posts, no DNS rebinding). Each turn costs agent usage.
Usage (B24, `agent/usage.py`): every `done` event carries `turn_usd` and `used_usd`; notices and pauses are percentages of
the chat's or worker's budget (`CHOPPER_AGENT_BUDGET_NOTICES`, `CHOPPER_AGENT_BUDGET_PAUSES`). While paused, `send` holds
messages behind an approve task. The state is rebuilt from the chat's transcript, so it survives a restart. Turns
from before 2026-12-22 have no per-turn cost and count as zero.
Check: `probes/verify_agent_chat.py` (stub) and `--live` (the real agent).

## Live viewer (the Chopper app, B7)

```powershell
.\.venv\Scripts\python.exe -m chopper.viewer   # the app without opening its page; `-m chopper` opens it (locked, viewer/lock.py)
```

Streams every `Chopper_*` named desktop to the browser as MJPEG (default 4 fps, 1 fps
while nothing moves; only changed pictures are sent). Everything else reaches the page over one open connection
(`/api/events`, `viewer/push.py`). Whoever changes something says so at once; a look at everything every 30 s (`CHOPPER_VIEWER_PUSH_LOOK_S`)
catches what nobody told and notes it in `logs/missed_signals.log`. Browser windows draw pictures only while the page is in front of someone.
A read-only capture helper is launched onto the desktop being watched, the same way
as the worker, and composites its windows with `PrintWindow`. The helper never sends
input. It stops when no one is watching or the desktop has had no windows for 20 s.
A desktop whose windows all closed (session ended, helper still lingering) is hidden.

The Chopper app (`viewer/static/index.html`) also shows: Chopper's browser window as a screen (the
browser surface writes `logs/browser_live.jpg` at `CHOPPER_BROWSER_LIVE_FPS`, default 1, 0 = off; deleted
on `browser_close`, treated as closed after `CHOPPER_VIEWER_BROWSER_STALE_S`); the latest runs from
`chopper.db` with one tick per step filling in live (passed, failed, skipped, current); "AI calls" per run
(`agent_assist` rows: 0 for a plain replay); and a version tree per Chop (status, created by, parent).
Config: `CHOPPER_VIEWER_HOST/PORT/FPS/JPEG_QUALITY/MAX_WIDTH/IDLE_STOP_S/EMPTY_EXIT_S/RUNS_LIMIT/BROWSER_STALE_S`.
Layout (2026-12-12, `feat/ui-chopper-shell`): a fixed, non-scrolling shell. A rail picks one side view (run board of
strips, Tasks, background agents, Chops, Teach; Terminal as a pull-up panel), the screens grid (Grid/Focus) fills the
middle, the chat is on the right, a status bar holds the browser in use, AI calls and the task count; new tasks raise a notice.
Desktop tiles (2026-12-14) show the union of the desktop's visible windows plus `CHOPPER_VIEWER_CROP_MARGIN` px (default 24;
-1 = the whole desktop), so a small app fills its tile.
Run to screen (2026-12-13): a replay writes the screens it uses to `logs/run_screens/<run_id>.json` (its hidden desktops
and its browser window prefix `r<tag>-`); `/api/runs` adds them as `screens`, so a strip and its screens link both ways.
Fonts: IBM Plex Sans/Mono (SIL OFL 1.1, `viewer/static/fonts/`), served by `GET /fonts/<name>.woff2` so the page works
offline. Element ids the probes use are unchanged; panels behind the rail need a click on `#nav-<view>` first.
Localhost only, no authentication. Desktop frames stay in memory; the browser frame is one overwritten
file under `logs/` (unredacted pixels, gitignored). Check: `probes/verify_mission_control.py`.

## Teach mode (B15, browser)

The Chopper app's Teach panel (`POST /api/teach` start/stop/discard/save, `GET /api/teach`) opens window
`CHOPPER_BROWSER_TEACH_WINDOW` (default `teach`) for the user. `trajectory/teach.js` reports trusted clicks, typed
values (on change, blur, or before the next click) and Enter through a page binding; `trajectory/teach.py` names each
element from the aria snapshot (point + role + name; the snapshot taken before the event when a click navigates,
re-read every `CHOPPER_BROWSER_TEACH_SNAPSHOT_S`), and a page load `CHOPPER_BROWSER_TEACH_NAV_GAP_S` after the last action
becomes a navigate step. Saved as a version `created_by='human'` (DB.md D28). Check: `probes/verify_teach.py`.

## Verified on this machine

Three consecutive isolated sessions, each: desktop created and verified from
inside the worker, Notepad launched via `CreateProcess` + `lpDesktop`, window
discovered by HWND, UIA tree exported, `PrintWindow` screenshot with real pixels
(960x546, luminance range 18-255), `set_value` confirmed by ValuePattern
readback, `WM_CLOSE` cleanup, desktop handle released, no stray processes. The
same flow passes through the MCP server over stdio.

Message/pattern tools, two isolated runs of `probes/verify_new_tools.py`
(`artifacts/20261020_185337_verify_new_tools`, `.../20261020_185411_verify_new_tools`),
all checks PASS: `post_text` into modern Notepad's 'Text editor'
(RichEditD2DPT), including a non-BMP character, confirmed by ValuePattern
readback; `post_text` refused on an element with no own HWND and on
control characters; `set_control_text` exact readback on charmap 'Characters to
copy' (RICHEDIT50W); `toggle_control` 0->1->0 on charmap 'Advanced view';
`invoke` on 'Advanced view' runs the UIA InvokePattern path with or without
`msaa_fallback`; `msaa_fallback` on charmap 'Character Grid' (no
InvokePattern) runs `accDoDefaultAction`, and on the 'Font' ComboBox returns
ok=false; `end_session` all_ok, no stray notepad/charmap processes.

Browser (2026-10-24, headless Edge, through the MCP tool layer, 1 run each):
`browser_navigate`, `find_elements`/`find_near`/`get_ui_tree` on the aria snapshot,
`browser_type` with readback + submit (DuckDuckGo HTML), stale/unknown ref refused,
`file://` refused. A link download landed in `artifacts/downloads`, `wait_for_file`
confirmed it, and Notepad opened it on a named desktop.

Record and replay (2026-10-27): an 8-step terminal + Notepad + browser recording replayed
3/3 times with no model calls; a changed page stopped the replay safely with a failure bundle;
version 2 and rollback worked (`probes/verify_record_replay.py`, 11/11).

Chat tabs (2026-11-07, `probes/verify_multi_chat.py` 6/6): the Chopper app keeps one `AgentAdapter` per chat id (`c1`..,
`CHOPPER_AGENT_MAX_CHATS`, default 3); `GET /api/chats`, `POST /api/chat/new`, `/api/chat/close`, and `chat` on
`/api/chat` and `/api/chat/stop` (default `c1`, so older clients keep working).

Screens stay until closed (2026-11-07, `probes/verify_screen_handover.py` 8/8 x3): with `CHOPPER_SCREENS_HANDOVER=true`
(default) `end_session` sends the worker `detach` and `browser_close` leaves the page open; the Chopper app marks them
finished, adopts handed-over browser windows (`logs/browser_<key>.json` meta), and its x (`POST /api/screens/close`) sets the
desktop's `Local\Chopper_close_<desktop>` event or closes the page by target id. Workers are created with an explicit
handle inherit list (`winapi/process.py`). Probes set the flag false.

Chained Chops and copied text (B26 part 1, 2026-12-24, `probes/verify_chop_chain.py`): `list_chops` returns a card per Chop (what it does,
the user's directions, inputs, copies, start site, may it send). `replay(slug, params, window=...)` runs in that window and leaves it open;
if it is already on the Chop's site the first page load is skipped. `browser_copy_text(name, ref | where, changed_from)` waits until
the text has stood still for 2 s (counted from its last change, not anew for each copy) and keeps it in memory; `{{copied:<name>}}` puts it into `browser_type`, `set_value` or `save_text` (never into a command).
`save_text(name, text, append)` writes `data/files/<name>.txt` (`CHOPPER_PROFILE_FILES_DIR`) and never overwrites. A replay notes what was at the copy's
place before it acts, so an old answer is not taken for the new one; nothing new for `CHOPPER_BROWSER_COPY_IDLE_S` stops the run.

End of a job (2026-12-25, `probes/verify_finish_job.py`): every process keeps a quiet log of its successful steps (`trajectory/record.py` `JOB`,
up to `CHOPPER_REPLAY_JOB_MAX_STEPS`). `job_steps` lists them; `finish_job(save_as, title, params, leave_out, directions)` ends the job's sessions and
windows and leaves the app two questions, which it carries out itself, so the agent may be gone: save the steps as a Chop
(`trajectory/offer.py`, DB.md D39) and close the windows. A job that ran a Chop, a pack, a worker or made a document is not offered.

Page pictures (B26, 2026-12-25, `probes/verify_page_pictures.py`): `browser_screenshot(reason, window)` returns what a window shows as an image
the agent can see. The user allows it per site in the Chopper app (for this job, always, or not at all); `core/pictures.py` keeps the
"always" list. Password fields and vault values in fields are blacked out, nothing is written to disk, each picture is audited.

Chrome extension (B25, 2026-12-23, recommended; `probes/verify_extension.py` 18/18): `extension/` (Manifest V3) works in tabs it
opens in the user's Chrome, in a "Chopper" group. Chrome starts `surfaces/browser/bridge.py` as its native messaging host;
the bridge serves one WebSocket per Chopper window on 127.0.0.1 behind a secret path and speaks CDP, so `surface.py` attaches
Playwright to a tab the same way as to Chopper's own Chrome (refs, guard, backstop, Chops unchanged). The relay answers
browser-level commands itself; other tabs and all cookie commands are refused. On only after the user accepts the risks in
the Chopper app (`POST /api/extension`); `CHOPPER_BROWSER_EXTENSION=false` ignores it. Without it: Chrome mode, below.
Teach uses it too. When every Chrome window is minimized, a Chopper window is a minimized Chrome window of its own (`tabs.create`
would raise Chrome over the user's work). `browser_navigate` returns `data.browser` (`extension` or `chopper`). `browser_wait(text, gone, timeout_s)` waits for a text,
its end, or (no text) until the page's text has stopped changing.

Chrome mode (2026-11-04, the fallback without the extension; `probes/verify_chrome_mode.py` 10/10 x2): `CHOPPER_BROWSER_MODE=chrome` launches the
installed Google Chrome as a normal process on `data/chrome_profile` with a loopback debugging port and the windows
attach over CDP (live frames need `--enable-features=CDPScreenshotNewSurface`, `--disable-features=CalculateNativeWinOcclusion`).
The Chopper app's "Sign in (Chopper lets go)" (`POST /api/chrome/signin`) closes it and opens the profile in a plain
Chrome for the user; "Done signing in" closes that and Chopper takes the profile back. `CHOPPER_BROWSER_MODE=chromium` =
Playwright's Chromium (probes pin it).

Documents on the fly (2026-11-04, `probes/verify_resume_upload.py` 12/12): `make_document(name, markdown, format)` writes
PDF (Chromium) or Word (python-docx) into `data/resumes/` with placeholders resolved in process (replaces `make_resume`);
`ask_user_for_file(prompt, window)` shows a File needed task with a file picker in the Chopper app, the file lands in
`data/uploads/<task>/` and its name comes back through `wait_for_user_tasks`; `read_document(file)` reads PDF, DOCX and any text file
(CSV...) from the upload folders, redacted and paged; a picture the user handed over comes as a picture (`probes/verify_any_file.py`). Dependencies: pypdf 6.21.4, python-docx 1.2.0, markdown-it-py, jinja2.

Background workers, resumes, uploads, questions (2026-11-04, `probes/verify_agent_workers.py` 7/7,
`probes/verify_resume_upload.py` 8/8): `start_worker` / `list_workers` / `wait_for_workers` / `stop_worker`; Mission
Control's pool runs `CHOPPER_AGENT_MAX_WORKERS` (3) at once, each a hosted agent with role `worker` (cannot start
workers), with an Agents panel (Stop, Stop all). `read_profile` (redacted base resume + answers from `data/profile`),
`make_resume` (Markdown with placeholders -> PDF in `data/resumes`, details filled in process), `browser_upload` (file
input or file-chooser button, upload folders only), `ask_user` (a question task with a typed answer). Guard safe names
(`CHOPPER_GUARD_SAFE_NAMES`): Easy Apply, Next, Review... pass; Submit application is held.

Guardrails and tasks for the user (2026-11-03, `probes/verify_guardrails.py`): submit-like actions (browser submit
controls, risky-named buttons, Enter in a form field, desktop Submit-type buttons) return `APPROVAL` with a task id and
wait for the user in the Chopper app (Approve runs exactly that action once; Review in browser; Reject); a page posting a
form by itself is blocked and becomes a review task (trusted hosts pass); `request_user_browser` logins/captchas are
tasks too; `wait_for_user_tasks` returns outcomes while the agent works elsewhere; replays wait at approved steps and
`replay_many` shows one batch. Settings: `CHOPPER_GUARD_*`, `CHOPPER_TASKS_*`.

Answers reach the agent (2026-12-27, `probes/verify_approval_news.py`): an answer the agent has not heard yet comes with the next result of any Chopper tool
(`data.user_answered`, once), and the app says when an answer was not picked up. An agent outside the app that has ended its turn cannot be woken: type "continue" there.

One window per site (2026-12-27, `probes/verify_one_window.py`): `browser_navigate` with a new window name on a site the agent already has open uses the open window and says so
(`data.note`, `data.window`); a second one needs `second_window_reason`. Not reused: a page with unsent input or one waiting for the user. Replays keep their own windows; the extension's tabs
are not limited. `CHOPPER_BROWSER_ONE_WINDOW_PER_SITE=false` switches it off. A window the user closes by hand leaves the app at once (`probes/verify_closed_by_hand.py`).

New tabs (2026-12-25, `probes/verify_new_tabs.py`, headless and `--real`): when a click opens a new tab, work goes on there (`data.new_tab`), and in the
earlier tab once it closes (`data.tab_closed`). In real windows the address is caught and opened in a minimized window, because Chrome comes to the front for
every new tab. Through the extension it opens in Chopper's own tab.

Browser windows (2026-11-02, `probes/verify_browser_windows.py`, 11/11, 3 runs): every browser tool takes `window`
(default `main`; `browser_windows` lists them, `browser_close(window)` closes one). One shared Chromium serves every
window of every Chopper process: the first process launches it on the persistent profile with a loopback-only
debugging port, every window connects over CDP from its own thread (parallel), as its own minimized OS window. 3 browser
Chops with `replay_many`: 4.7 s vs 11.7 s one after another, each typed its own param, the Chopper app showed 3 windows;
a held failure stays open while another browser replay completes; a handoff acts on its own window only.

Real browser window (2026-11-01, `probes/verify_real_window.py`, 11/11, 3 runs): Chromium opens as a real window,
minimized without taking focus, and keeps streaming; persistent profile (a cookie survived a restart); a second process
on the profile gets a clear error; a captcha page returns `user_needed`; `request_user_browser` shows a card in Mission
Control, Show browser brings the window up, Done minimizes it and tells the agent; `web_search` answered; with
`--disable-quic` no Chromium process listens on any socket. Settings: `CHOPPER_BROWSER_HEADLESS`, `_PERSISTENT`,
`_PROFILE_DIR`, `_START_MINIMIZED`. Probes run headless with a fresh profile.

Web search (2026-10-31, `probes/verify_web_search.py`, 9/9, 3 runs): local fake engines prove the order, the skip
reasons (bot check, no results), redirect-link unwrapping, redaction and the all-blocked error; on the real web only
Bing answered the headless browser (Google "unusual traffic", Yandex and Brave captcha, Mojeek 403, DuckDuckGo HTML
error page); `wikipedia` returned a summary; a recorded search + lookup replayed with 0 model calls.

Browser read text (2026-10-30, `probes/verify_browser_read_text.py`, 9/9, 3 runs): a local
paragraph read back exactly, `max_chars` truncates, a name came back as `{{PERSON_1}}`, a ref from
before a navigation is refused as unknown and one whose text the page rewrote is refused as stale,
and a recorded read replayed 3/3 returning the same text with 0 model calls.

Repair loop (2026-10-27, `probes/verify_repair.py`, 11/11, 3 runs): a renamed page field and a changed Notepad
element path were repaired by an element swap, replayed green and became the current version; a proposal adding an
installer command was rejected; rollback returned to v1. Not verified: repairs with insert/delete, the
`user_approved` path, repair on a chop with approved steps, a real (not DB-edited) desktop app change.
Resume (2026-10-27, `probes/verify_repair.py` 15/15, 3 runs): the browser repair continued the held run at the failed
step (navigate not re-run, prefix recorded as skipped); closing the held Notepad window made the guard refuse the
resume, the full replay listed the re-run steps and needed `user_approved`.
Edge cases (`probes/verify_repair_edges.py`, 15/15, 3 runs): inserts at the failed position resume, inserts
earlier fall back; the guard (internal state hash with values, all windows of the held sessions + the page, D20)
catches browser field values, Notepad text and extra windows; expiry is checked on every tool call; runs of dead
server processes are marked failed when the store opens (`run.owner_pid`). An idle agent still keeps a held run
open until its next call.

Text fields without a name (2026-12-28): when a page does not say which label belongs to a field, the words in front of it count as its name, in
`find_elements`, replay and Teach. Two fields with the same words stay nameless, and a replay stops when several nameless fields fit.
A step whose element name the privacy filter hid is found again after a restart, by a mark made with this PC's own key (DB.md D41).
`probes/verify_label_beside.py` 8/8; the public RPA Challenge 70 of 70 in 4 of 4 runs (`probes/bench_rpa_challenge.py`, `docs/benchmarks/rpa-challenge.md`).

## Not verified — do not present as working

- Physical mouse/keyboard input on a named desktop (SendInput, SetCursorPos).
  `click` / `type_keys` refuse there with UNPROVEN; they only run in an approved
  `isolated=false` session, and only charmap is verified
  (`probes/default_input_probe.py`, 3/3 runs).
- `post_text` outside notepad.exe's RichEditD2DPT; the control must honor
  posted `WM_CHAR`. Modern Notepad ignores `WM_CHAR` newlines, so they are
  rejected.
- `set_control_text` beyond the one charmap RichEdit control.
- `toggle_control` beyond one classic Win32 checkbox in charmap.
- The new tools stamp `evidence_level: "verified"` only for the proven
  (executable, control class) pairs: notepad.exe/RichEditD2DPT,
  charmap.exe/RICHEDIT50W, charmap.exe/Button. The same class in any other
  app is `unproven`.
- A state-changing MSAA default action through `invoke`. The fallback path
  runs, but Win32 checkboxes expose InvokePattern (so the UIA path is taken),
  and the only target exercised ('Character Grid') treats it as a no-op.
  `msaa_default_action` is always `evidence_level: "unproven"`.
- Any app other than Notepad. `launch_app` accepts anything but stamps
  `evidence_level: "unproven"`.
- Packaged UWP apps (Calculator launches, no window ever appears).
- Drawing in modern Paint with mouse messages. `probes/paint_probe.py` posted and sent
  `WM_LBUTTONDOWN/MOUSEMOVE/LBUTTONUP` strokes to all 6 Paint windows (MSPaintView,
  DesktopChildSiteBridge, InputSiteWindowClass, InputNonClientPointerSource, AfxWnd140u,
  top-level). No ink on the canvas across 3 runs (`artifacts/20261021_2125*_paint_probe`),
  plus a centre-only stroke run (`PROBE_CENTER=1`, `20261021_212954_paint_probe`), so canvas
  size is not the cause.
- Screenshots of GPU-rendered, Electron or Chromium windows.
- `invoke` against third-party controls beyond the charmap checkbox above;
  earlier evidence covers an own-process native Win32 button.
- Replay: cancelling inside a step (it stops before the next one), params inside longer text, window class-only fallback, desktop element
  re-find after a path change, replay after a server restart (placeholders are per process).
- Browser: reading text on real sites (only a local page), select/check on real sites (local page only) and custom dropdowns, logged-in
  sites (fresh profile per start), sites beyond DuckDuckGo HTML and a local page,
  3-run repeatability. Headless DuckDuckGo search returned a bot challenge.

A Win32 named desktop is an isolation convenience, not a security boundary.

## Implementation notes

- `EnumWindows` fails with `ERROR_INVALID_HANDLE` (6) on a freshly created
  desktop that has no windows yet; that specific case is treated as an empty
  list. The PoC never hit it because it always enumerated after launching.
- The worker keeps fd 1 private for IPC and redirects stray prints to stderr,
  which is captured in `worker_stderr.log` per run.
- The launcher PID is not the window-owning PID. Both are reported.
