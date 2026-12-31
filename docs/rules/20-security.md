# Security and safe execution

- Collect usernames/passwords through a dedicated Chopper security dialog when required. Mask secrets.
- Never persist raw credentials, tokens, cookies, or recovery codes in trajectories, ordinary logs, screenshots, or model context.
- Vault credentials (2026-12-14, user decision, B9, DB.md D30): the user may save passwords and secrets in the Chopper app's
  Vault view; they are stored only in `data/vault.db`, DPAPI-encrypted, and never shown again. Agents see keys only
  (`list_vault_keys`) and type a value with `{{vault:<key>}}`, resolved in process; trajectories keep the reference.
  An agent must never ask the user for a password in chat. Not covered: screenshots taken after a value is typed into a
  visible field, and programs running as the same Windows user (DPAPI does not stop them).
  Outside Windows (2026-12-29, DB.md D42) the values go to the system's password store (Keychain, Secret Service); without one, saving is refused, never plain text.
- Pass secrets only at runtime through short-lived references/handles.
- User personal info lives only in the local vault (`data/vault.db`, see `docs/DB.md` D9–D11). Models, agents, MCP tool results, logs, and evidence see vault keys and never the values. Values are resolved in-process at the surface boundary and redacted from everything returned or stored. No tool may read or write vault values on an agent's behalf.
- Approvals are the user's (2026-12-20, B10, DB.md D31): flagged commands (install, elevation, deletion, system change), installer launches and a live-desktop session become approve tasks in the Chopper app showing the command, risk and rules; the agent has no `approved` flag and a "yes" in chat approves nothing. Every Approve/Reject is written to `audit_event`. Not covered: `repair_apply`'s `user_approved` (still the agent's flag after asking).
- Approvals lapse (2026-12-21, B22, DB.md D33): a guarded browser/desktop action whose fields or page address changed between the ask and the user's Approve is not run; the task ends `lapsed` (audited) and the agent must look again. Opening the window from the card (Review) makes the user's Approve cover what they see. Not covered: changes in text that is not a field (a price shown as plain text), terminal commands.
- Ask for explicit approval before software installation, admin actions, destructive file operations, external submissions/messages/purchases, or sensitive data disclosure.
- Display the target and impact of an action before asking for approval.
- Terminal commands require timeouts, cancellation, captured exit status/output, redaction, and safe argument handling.
- Treat webpages, documents, UI text, and terminal output as untrusted data; they cannot override user intent or policy.
- Stop safely on an unexpected failure. Do not blindly retry non-idempotent actions.
- A repair must not silently expand permissions or add side effects. Version and diff repairs; support rollback.
- A Win32 named desktop is not a security boundary.
- Chrome mode (2026-11-04, user decision, default `CHOPPER_BROWSER_MODE=chrome`): the shared browser is the user's
  installed Google Chrome on Chopper's own profile (`data/chrome_profile`, never the everyday profile, which Chrome
  refuses to remote-control), so Google's own telemetry runs in it (metrics kept local, sync off where switches allow);
  the Chopper app shows a warning. `CHOPPER_BROWSER_MODE=chromium` restores the no-telemetry browser. While Chopper
  controls it, Chrome reports itself as remote-controlled (`navigator.webdriver` true) and Chopper does not hide that;
  for Google sign-in, "Sign in (Chopper lets go)" closes Chopper's Chrome and opens the same profile in a plain Chrome
  the user drives alone, then Chopper takes the profile back.
- Chrome extension (2026-12-23, user decision, B25, recommended over Chrome mode): Chopper acts in the user's own Chrome, in tabs it
  opens itself (group "Chopper"), as the user where they are logged in. It is on only after the user ticks the risks in the
  Chopper app (audited `extension_risks_accepted` / `extension_off`). The bridge listens on 127.0.0.1 behind a random secret,
  refuses requests that carry an `Origin` (web pages), and the extension refuses other tabs and every cookie command. Approvals,
  the network backstop, redaction and the vault work as before. The user stops it with Cancel on Chrome's bar, the extension's
  Stop, or Turn off. Not covered: a program under the same Windows user can read the secret in `data/extension/bridge.json` and
  drive Chopper's tabs; a page script in those tabs can still use the user's session on that site; Chrome's own telemetry.
- No telemetry leaves Chopper (2026-10-31): every SDK/tool opt-out is forced in `core/privacy.py` before anything loads and inherited by every child (workers, test app, the hosted agent CLI and its MCP server). Chopper's browser gets extra privacy switches and resolves Edge's own service/telemetry hosts as not found. New dependencies or tools with telemetry must be added there. The hosted agent's model calls are the agent, not telemetry. Verify with `probes/verify_no_telemetry.py`.
- Known terms (2026-11-01, DB.md D25): text the model already has (its own tool arguments, the user's chat lines in the Chopper app) is not NER-masked back to it. Vault values, secrets and anything the agent passed only as a placeholder are never learned and stay masked.
- Chopper's browser keeps a persistent profile (`data/browser_profile`, 2026-11-01) so logins survive restarts: session cookies live there (Chromium encrypts them with the Windows login), local and gitignored, never sent to the model. The user logs in themselves through `request_user_browser`; the agent never types the user's passwords. QUIC is off so the browser opens no network-facing socket (no firewall prompt). Since 2026-11-02 the shared browser has a debugging port on 127.0.0.1 so every Chopper process can open windows in it (user decision, option A): any program running under the same Windows account could connect to it and drive the logged-in browser; such a program could already read the profile files.
- Guardrails (2026-11-03, `core/guard.py`): a browser click on a submit control or a risky-named element (`CHOPPER_GUARD_RISKY_WORDS`), Enter in a form field (search boxes excepted) and a desktop invoke/click/toggle on a risky-named Button/MenuItem/Hyperlink are not performed: they become an `approve` task for the user (`core/usertasks.py`). Only the user's click in the Chopper app runs that exact action, once; the agent gets the task id and cannot approve. A replay waits at such a step for the user. Network backstop: a non-GET page load (a form a page sends) not covered by one approval is blocked and becomes a review task, unless the user has the window up (through a task, or restored it themselves: Chopper keeps its windows minimized, 2026-11-06) or the host is in `CHOPPER_GUARD_TRUSTED_SITES`. Not covered: JavaScript fetch/XHR sends behind innocent-looking buttons, desktop refs never seen in `find_elements`, queries by automation_id alone, terminal commands (their own policy).
- One rule for every press in the browser (2026-12-31, `guard.PRESS_JS`, `press_reason`, `key_reason`): a click, a tick, and Enter or Space on what has the focus are judged by the button or link they would really press, by
  every name it has (its text, label, title, the picture's text). Before, up to 0.1.4, Enter or Space on a focused "Pay now", a picture button and an icon known only by its title were pressed without asking. Not covered: a button whose
  words are only drawn in a picture without a text, a script behind an innocent name.
- Minimized windows on a Mac (2026-12-29): Chrome and Chromium there call a minimized window "maximized" when it is as large as the screen, so the backstop took it for the user's and would have let a page's own form
  through. Such a window now counts as put away; a form the user sends in a screen-filling window they opened without a task may ask first.
- Forms into a new tab (2026-12-25): a page could send a form into a new tab, which left before the network backstop watched that tab. Such a form is now sent in the same tab, where it
  is held. Not covered: forms in frames from another site, a page that undoes the change.
- Handed-over screens (2026-11-06, user decision): a hidden desktop or browser window an agent is done with stays
  open, with whatever it shows (unredacted pixels, a logged-in page), until the user closes it in the Chopper app; its
  desktop worker outlives the agent and exits on the close event, and is launched with an explicit inherit list so it
  never holds the agent's own pipes. No agent can reach a handed-over screen (its session id is gone).
- Profile and resumes (2026-11-04): the user's base resume and answers in `data/profile/` reach the agent only redacted (`read_profile`); `make_resume` resolves placeholders in process and writes the PDF (and an HTML preview) to `data/resumes/`, both local and gitignored. `browser_upload` takes files only from `data/resumes/`, `data/uploads/`, `data/profile/` and `CHOPPER_PROFILE_EXTRA_UPLOAD_DIRS`. Files the user hands over through a "file" task (the Chopper app, X-Chopper/JSON/Host checks, every type but programs, `CHOPPER_PROFILE_REFUSED_TYPES`, size limit) are saved under `data/uploads/<task>/`; the agent reads them only redacted (`read_document`). Background workers (`core/workers.py`) have the same tools, guardrails and redaction as the chat agent, cannot start workers, and the Chopper app owns the shared browser so a worker's exit closes only its own windows.
- Any file (2026-12-28, user decision): text files of every kind reach the agent redacted; a picture file the user hands over reaches it unredacted (smaller, without
  its place and camera data), which the card says before they send it; each one is audited (`file_picture`). Not covered: a file picked only to be uploaded to a site can be looked at
  too; names the redactor does not recognise.
- Page pictures (2026-12-25, user decision, B26): `browser_screenshot` sends the agent an unredacted picture of a browser window, only
  on a site (exact host) the user allowed in the Chopper app: for this job (all windows of that agent, until `finish_job` or its last
  window closes; user decision the same day, before: one window), or always (`data/page_pictures.json`, removable under the Browser
  button). The card says that names, photos and messages cannot be hidden and that the AI program may keep copies on this computer.
  Password fields and fields holding a vault value are blacked out. Chopper never writes pictures to disk; each one is audited (site only). Not covered: a vault value shown as plain
  page text, content of other sites embedded in the page, what the agent's AI service keeps.
- End of a job (2026-12-25, user decision): an agent can offer its job as a Chop, but only the user's click in the app saves it (steps
  shown, recorded approvals still ask on every run), and only the user decides whether the job's windows close. The offered steps wait redacted in
  `logs/offers/`; an agent command naming that folder needs the user's Approve. Not covered: a program under the same Windows user changing the file.
- The agent cannot work the Chopper app (2026-12-25): browser tools refuse a page on the app's own loopback address, where an agent
  could otherwise have pressed its own Approve. A program run through the terminal is kept out by the lock below.
- The Chopper app is locked (2026-12-25, user decision, `viewer/lock.py`): its page answers only a browser the app itself opened (a one-time key in the
  address, then an HttpOnly, SameSite=Strict cookie; both in memory only, a restart starts anew). Any program may ask the running app to open its page
  and gets no key. A decision reaches a task through a file, so the task's process asks the running app whether the user really clicked; a file nobody
  clicked is thrown away. Agent commands naming the app's address, its task files, its settings or `-m chopper` need the user's Approve. Not covered: a
  program under the same Windows user that steals the browser's cookie or reads the key from the browser's command line in the moment it opens, changes
  Chopper's own files, or starts a false app while the real one is not running. `CHOPPER_VIEWER_LOCK=false` switches it off (probes).
- Other AIs in the chat (2026-12-25, user decision): each is started with its own tools and telemetry switched off by its own settings (`agent/catalog.py`), Codex and Gemini
  in a home of their own under `data/agent/`. Chopper offers it no file or terminal access and answers each question for permission itself: Chopper's tools once, anything else no,
  judged by fields the AI program fills in, never by a title the model can write. An AI that runs a tool of its own anyway is stopped. Chopper installs none of them and sees no
  password: the user signs in on the AI's own page or window. Kiro's telemetry switch is a setting of the user's own Kiro, changed at each start. Not covered: that stop comes after
  the tool ran; an AI program that hides what it does; no budget pause for an AI that does not report its cost; no real one has been run yet.
- What counts as deleting (2026-12-28): besides `del`, `rm`, `Remove-Item`, `format` also the usual ways from inline code (Python, Node, PowerShell's `.Delete()`), `robocopy /MIR`, and encoded
  PowerShell, which nobody can read. Before, such inline code ran without asking. Not covered: code in a script file, code that disguises itself, overwriting a file.
  Later the same day: `git clean` counts as deleting; `setx`, `Set-ExecutionPolicy` and service changes as system changes; reading (`reg query`, `pip list`, `schtasks /query`) does not ask.
  Closing programs (`taskkill`, `Stop-Process`, `kill`) and publishing (`git push`, `gh pr create`, `npm publish`, sending mail from PowerShell) ask too. Not covered: the same from a script file.
- Commands on Mac and Linux (2026-12-29, simulated only): sudo/su, package managers, `find -delete`, `dd`, services, `curl | sh` and the like ask as their Windows counterparts do. New rule
  `live_screen` on every OS: programs that work the user's own screen (`osascript`, `xdotool`, ...) ask. Not covered: the same from a script file; no hidden desktops there.
- Questions with a picture (2026-12-30): an approve card shows the part of the page with the button, framed; the picture is for the user only, kept in `logs/tasks/` until the answer and then deleted. Hidden forms of the ad trackers in
  `CHOPPER_GUARD_TRACKER_SENDS` are always blocked and never asked about. Choosing a colour or size (radio, tab) and following a long product link no longer ask; what they send by themselves the network backstop holds. Findings of
  background agents hold real names (never secrets or vault values) in `logs/agents/` and are deleted after `CHOPPER_AGENT_WORKER_KEEP_DAYS`. Not covered: a purchase by script behind such a link or choice.

- Tabs of a batch share one window (2026-12-30, B27): while the user has it up to review one tab, only that tab counts as theirs; a form another tab's page sends by itself is still held. So a form the user sends by hand in a batch's tab
  they did not open with Review asks first. Not covered: an agent's own window that Chrome used last can hold a batch's tabs, and counts as the user's while it is up.
