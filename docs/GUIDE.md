# Using Chopper

For people using Chopper on Windows. Developers: see `chopper/README.md`.

## What Chopper is

Chopper runs automations on hidden Windows desktops, in a minimized browser window and in a terminal, so your own screen stays
free. It records what was done as a **Chop** and replays it later exactly, with no AI involved. An outside AI agent
only steps in to build a new Chop or to repair one when an app has changed.

## Install it (no Python needed)

Run `ChopperSetup-<version>.exe`. It installs for your Windows user only, asks for no admin rights, and adds **Chopper**
to the Start menu. The first start downloads about 400 MB once (the model that hides personal data from the agent;
also Chromium if you do not have Google Chrome). Windows may warn that the publisher is unknown: the installer is not signed.

- Your Chops, vault, resumes, logins and logs are in `%LOCALAPPDATA%\Chopper`, separate from a developer copy's data.
- **Quit** (bottom of the left rail) ends Chopper; closing the browser tab does not.
- To update, run the newer installer; your data stays. Uninstalling asks whether to delete your data (default: keep).
- To use Chopper from another agent (Codex, Gemini, Cursor, VS Code, Kiro, ...): **Agents** > **Connect another agent** shows the text to
  copy and where it goes. Chopper changes no other program's settings.
- A developer copy and an installed one use the same address, so only one of them can be open at a time.

The rest of this section is for the developer copy.

## One Chopper, four commands

Run every command from the `chopper` folder:

```powershell
cd chopper
```

| Command | What it is | Uses |
|---|---|---|
| `.\.venv\Scripts\python.exe -m chopper` | **The app.** Opens the Chopper app in your browser; you talk to the agent there. | Your real data (`data/chopper.db`) |
| `.\.venv\Scripts\python.exe -m chopper.mcp.server` | The same engine without a UI, for an outside agent. The agent in VS Code starts it for you through `.mcp.json`. | Your real data |
| `.\.venv\Scripts\python.exe -m chopper.demo` | **Only for filming.** Wipes and recreates a throwaway database in `data/demo/`, records one sample Chop, and opens the same app with two extra buttons. | `data/demo/` only |
| `.\.venv\Scripts\python.exe -m chopper.testapp` | A fake order form and drawing canvas, a safe app to automate in tests and demos. | Nothing |

There is only one Chopper. The demo mode is the same app on throwaway data.

## First-time setup

```powershell
cd chopper
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-deps
.\.venv\Scripts\python.exe -m spacy download en_core_web_lg   # redaction model, ~400 MB
.\.venv\Scripts\python.exe -m playwright install chromium     # Chopper's browser
```

The agent chat needs an agent CLI. The one supported today is Claude Code: Chopper finds it on your PATH or inside the
VS Code extension; set `CHOPPER_AGENT_CLI` if it is somewhere else.

**Fast or Careful (2026-12-27).** An empty chat on the usual AI has a second list, **How it works**. Fast thinks less: quicker and cheaper,
good for forms and lists. Careful (the start value) is better for repairs and websites the agent has not used before. It is fixed once you
send the first message. `CHOPPER_AGENT_FAST_EFFORT` sets how little Fast thinks.

**Another AI (2026-12-25).** A chat that is still empty has a list **AI for this chat**: OpenAI Codex, Google Gemini or Kiro. You install
the AI yourself (the chat shows the command) and restart Chopper. The first message says that you need to sign in; press **Sign in** and use the AI's own page or
window. It then works like the other one: Chopper's tools only, your approvals, its background agents are the same AI. The choice stays with the
chat; the next new chat starts with the AI you chose last. If an AI uses a tool of its own, Chopper stops it and says so. These AIs may not
report what a turn costs; then no budget pause comes. So far they were tested with a stand-in program only, not with the real AIs.

## The Chopper app (http://127.0.0.1:8765/)

The page opens only in a browser Chopper opened itself. If you see "Open Chopper from Chopper", press the button there or run
`python -m chopper` again: it opens in your default browser. After a restart, go on in the new tab or reload the old one.

Layout (2026-12-12): a rail on the left picks the side panel (**Board**, **Tasks**, **Agents**, **Chops**, **Teach**,
and **Terminal** at the bottom, also Ctrl+`); the screens fill the middle; the agent chat is on the right; the status
bar at the bottom shows which browser Chopper uses, the AI calls of the latest run and the open task count (click it for Tasks).

- **Board**: every recent run is a strip, grouped into Needs you (held for repair) / Replaying / Landed. A strip shows
  the Chop, its version, the step it is on, and its AI calls (0 for a plain replay); the ticks along its bottom fill in
  live. Click a strip for its step list; a failed one has **Ask agent to repair**. Desktop runs are buff, browser runs
  blue, held runs amber, failed ones red. An open strip outlines its screens in orange and has **Show screen**; a
  screen a replay opened names that run under its title (click it to open the run's strip).
- **Screens**: every hidden desktop Chopper is using, and its browser windows, live. Read-only. **Grid** shows them as
  equal tiles; click a screen (or **Focus**) to make it big with the others in a filmstrip under it; click it again to
  go back to the grid.
- **Your own Chrome, with Chopper's extension** (recommended): Chopper works in an orange "Chopper" tab group of your Chrome,
  in the background, with your logins; it cannot reach your other tabs. Click **Browser: ...** in the status bar, read the
  risks and tick them. Then add it from the Chrome Web Store (once it is there; the setup page has the button) or from this PC
  (open `chrome://extensions`, turn on Developer mode, Load unpacked with the folder shown). Use one of the two, not both. The status bar then says "your Chrome (extension)". The risks: Chopper acts as you on sites where you
  are logged in, so a mistake or a page that misleads the agent can affect real accounts; Chrome's permission covers all
  websites; other programs under your Windows account could use the connection; some sites forbid automation. To stop it in
  one tab, press **Cancel** on Chrome's bar or **Stop** in the extension's menu (the tab stays yours). **Turn off** in the
  same place goes back to the separate browser. Files a page
  downloads in your Chrome are not picked up by Chopper yet.
- **Separate Chrome** (without the extension): Chopper's browser is your installed Google Chrome on a separate Chopper profile (not your
  everyday one). To sign in with Google, click **Browser: separate Chrome** in the status bar, then **Sign in (Chopper lets go)**: Chopper closes its Chrome and
  opens that profile in a normal Chrome; sign in to Google, LinkedIn and your job sites, then click **Done signing in**.
  You stay signed in from then on. Do it before starting a job (it closes Chopper's windows). Google's browser
  telemetry is on in this mode; `CHOPPER_BROWSER_MODE=chromium` switches back to the private, silent Chromium.
- **Chats**: the chat pane has tabs. **+** next to the tabs starts another conversation with its own agent (up to 3,
  `CHOPPER_AGENT_MAX_CHATS`); chats work at the same time and share the screens, the browser and Tasks for you. Each tab
  has its own Stop; its ✕ ends that chat and deletes its transcript. Open chats come back after a restart of Mission
  Control (kept in `logs/chats/`), and the agent picks up the same conversation. Names you typed in any chat are not masked back to any of them.
- **Screens stay until you close them**: when an agent is done with a hidden desktop or a browser window, the screen
  stays in the Chopper app with a **finished** badge, its apps or page still open, until you click its **✕**. The ✕
  also closes a screen an agent is still using (it is told and stops using it). A finished desktop whose windows are
  all gone closes itself. `CHOPPER_SCREENS_HANDOVER=false` brings back the old behaviour (close at once).
- **Tasks for you**: under a screen, a highlighted **Tasks for you (N)** list shows what only you may do there; the
  tab title, the rail's Tasks badge and the status bar show the count, and each new task plays a chime and pops up a
  notice (**Show** jumps to its screen). Tasks with no screen of their own (a batch of runs, a question, a file) are in
  the **Tasks** panel, which opens by itself when one arrives.
  - *Log in / Solve the check / Review*: **Show browser** brings that window up, you do it yourself, **Done** puts it
    away and the agent carries on. Never give the agent your password.
  - *Approve?*: Chopper never presses a button that sends, buys, posts, deletes, applies or confirms on its own (a submit
    button, a button named Send/Pay/Apply/..., Enter in a form field, a desktop Submit-type button). **Approve** makes
    Chopper do exactly that one action; **Review in browser** lets you check the page and send it yourself (then
    **Done, I did it myself**); **Reject** stops it. A page that tries to send a form by itself is blocked and shows up
    for review. Several runs of the same Chop (Run rows, `replay_many`) show one group: untick runs you don't want,
    then **Approve selected**.
  - The agent keeps working in its other windows while a task waits, and is told when you finish.
  - *Your answer is saved. The agent has not picked it up yet*: an agent you use outside the app (in an editor or a
    terminal) hears your answer the next time it uses Chopper. If it has already stopped, type "continue" there.
  - Closing a browser window with its own x is fine too: it leaves the Chopper app within a few seconds. An agent keeps to
    one window per site; it can open a second one only when it gives a reason, for example to compare two pages.
- **Background agents**: for a big job ("apply to these 10 jobs") the chat agent starts worker agents, 3 at a time
  (the rest queue; `CHOPPER_AGENT_MAX_WORKERS`). Each works in its own browser windows, so they never mix. The panel
  shows each one's job, state (running, waiting for you, done...) and recent steps; **Stop** ends one, **Stop all**
  ends every one. Each worker is a separate agent session: usage adds up.
- **Agent**: the chat. Type what you want; the agent works only through Chopper's tools (no shell, no file edits).
  Each tool it calls shows with a check or a cross. **Stop** ends the agent's current work.
- **Runs**: the latest runs, one tick per step (green passed, red failed, grey skipped, blue pulsing = running now),
  and **AI** = how many times the agent was involved in that run (0 for a normal replay).
- **Run a Chop with other values**: in **Chops**, press **Run**. There is a box for each value the Chop asks for (you, or the AI, chose them when it was made);
  **Add row** runs it for several at once, **Stop** ends it before its next step. This uses no AI. Or ask the agent: "run the price check for these three products".
- **Versions**: each Chop's history, e.g. `v1 verified · recorder -> v2 verified · repair`.
- **Terminal**: commands Chopper ran and their output.

## Your first Chop

Ask in the chat, for example:

- *"Record a Chop called 'order-entry': open the test app, type Acme Corp as Customer name and press Submit order.
  Make the customer name a param called name."*
- *"Replay order-entry."* (no AI calls; you see the ticks go green)
- *"Replay order-entry with name Globex."*
- *"Run order-entry for Acme Corp, Globex and Wonka Foods in parallel."* (one hidden desktop each)

Recording saves only actions that succeeded. A param marks a value you want to change on each run.
Replaying, parallel runs and repairs from the chat are tested; recording a new Chop through the chat has not been
tested end to end yet (recording itself is, from an outside agent and from scripts).

### When a job ends

You do not have to ask for a recording beforehand. When a job is done and the agent thinks you will want it again, the app asks
**Save this job as a Chop?** and shows its steps; change the name if you like. Nothing is saved without your click.
Then it asks whether to close the windows the job used. **No, let me choose** lists every open window with its own Close button.
Press Esc to answer later: the question stays in **Tasks**.

### Teach it by hand (browser)

In the Chopper app, open **Teach** on the rail, type the page to start on and click **Teach**. A browser window opens for you (with the extension: a tab in your own Chrome, where you are logged in; your other tabs are not watched);
do the task yourself (type into fields, click buttons and links, pick from dropdowns, tick boxes, press Enter). The panel lists each step as you go.
Click **Stop teaching** (or just close that page), tick the typed values and dropdown choices that should change on every run and name them (e.g. `customer`),
give the Chop a name and **Save Chop**. Then ask the agent: *"Run add-order for Ravi in Delhi, Meera in Chennai and
Zoya in Pune."* Passwords are never recorded: log in to the site before replaying. Not recorded yet: custom (non-native) dropdowns
beyond their clicks, drag and drop, file uploads. A step marked "not sure which element" may not replay; teach it again.

**Copy a text and use it.** While teaching, press the page's own Copy button, select a text and press Ctrl+C, or click **Copy a text**
in the panel and then the text in the page (arrow up takes a bigger part). On every run Chopper waits until the text at that place
is there and has stopped changing, so a chat answer is copied when it is finished. Then either paste it into another field of the page,
or name a file and click **Save to text file** (a new file every run, or tick *add to the same file every run*). Saved files are
listed in the **Chops** view; click one to open it. An example: teach it to ask an AI site one question, copy the answer and save it;
make the question an input; then ask the agent *"ask it these five questions and summarise the answers"*.

**Any directions for Chopper?** When you save, you can write what a run should know: *"If a popup appears, close it. Use the newest
reply."* The agent reads this when it decides whether a Chop fits and when it repairs a broken step. Plain replays do not read it, and it
never replaces your Approve. Change it any time in the **Chops** view.

**Chops inside bigger tasks.** The agent splits your request into parts, uses a Chop only where it really fits, and does the rest itself
in the same window. It tells you its plan first when a Chop may send something or it is not sure.

## Documents: your profile, your files, documents made on the fly

- **Made on the fly:** the agent writes a resume, cover letter or any document and saves it as **PDF or Word**
  (`make_document`) in `data/resumes/` (a PDF gets an `.html` preview next to it). It sees your name and contacts only
  as placeholders; Chopper fills your real details in when it writes the file.
- **Your files when it needs them:** the agent can ask for a file ("Upload your latest resume"). A **File needed** task
  appears under the screen with **Choose file / Send file**; the file is saved in `data/uploads/` and the agent can
  read it (masked) and upload it to a site. Any file up to 15 MB is taken except programs (`CHOPPER_PROFILE_REFUSED_TYPES`,
  `CHOPPER_PROFILE_UPLOAD_MAX_MB`). The agent reads PDF, Word and every text file (CSV, JSON...), and sees pictures as they are:
  names in a picture cannot be hidden. Excel files are taken but not read yet: save the sheet as CSV.
- **Optional profile:** put your resume (`.pdf`, `.docx`, `.md` or `.txt`) and an `answers.md` with standard answers
  (notice period, years of experience, salary range, work authorization...) in `data/profile/`, so the agent does not
  have to ask every time.
- Questions your answers don't cover show up as **Question** tasks with a box to type the answer.
- Only files in `data/resumes/`, `data/uploads/` and `data/profile/` can be uploaded to a site.

## Vault: passwords and personal details

**Vault** on the rail stores things Chopper should type for you: a password ("Password or secret") or personal info
(email, phone). Type a label (the key fills itself in), pick the kind, type the value (hidden), **Save**. The value is
encrypted with your Windows login and never shown again, not even to you; use **Change** to replace it.

Agents see only the key and write `{{vault:linkedin.password}}` where the value goes; Chopper types the real value
itself and masks it in everything the agent sees. A recorded Chop keeps the key, so replays log in by themselves. Never
paste a password into the chat; put it in the Vault instead. Deleting an entry makes Chops that use it stop at that step.

## Task packs: one recipe per kind of task

Chopper keeps a **pack** per kind of task: **Apply to jobs**, **Compare prices and shop**, **Draw a picture**, **Set up a work machine**. A pack
says which sites to check first (for jobs: LinkedIn Jobs, then Naukri, Wellfound, Indeed India), which tools to use, which
extra buttons always need your approval (e.g. "Buy now"), and a short recipe. The agent looks for a fitting pack before
it starts, so it goes to the right places first and spends fewer tokens finding its way.

In the Chopper app, **Packs** on the rail lists them: **Use this pack**, fill in its inputs (defaults are filled),
**Start**, and the chat agent gets the task with that pack. "Start a pack" also sits on the empty screen grid.

A pack can also have a **flow**: your recorded Chops in order, replayed without the AI, with small typed questions in
between (for example "a greeting line for this person"). The AI only answers those questions, and an answer is
remembered (`data/packs/<pack>/answers.json`), so the same question is not asked twice. Your own packs go in a folder
named in `CHOPPER_PACKS_DIRS` (one folder per pack with a `pack.yaml`); a company can ship its packs the same way.

**Set up a work machine** installs what a team needs from the sources the company allows (its catalog first,
then winget, then the vendor's own site). The agent first reads the proxy and firewall state and what is already
installed (these checks need no approval), shows you a plan, and installs one item at a time, per user, only after
you say yes. It never accepts license terms for you and never asks for admin rights; items that need admin are listed
for IT. A company can put its catalog and rules in its own `onboarding` pack (same name, in `CHOPPER_PACKS_DIRS`).

## When a replay breaks

If an app changed (a renamed field, a moved button), the replay **stops at that step** and saves a failure bundle
(screenshot and nearby elements) in `artifacts/`. The run stays open for a few minutes. Click **Ask agent to repair**
on that run: the agent proposes the smallest fix, Chopper re-runs it, and only if it passes does it become the new
version (v2). Ask *"roll back order-entry"* to go back to the previous version.

## Using Chopper from an agent in VS Code

`.mcp.json` registers Chopper. After Chopper's code changes, run `/mcp` in the agent and reconnect `chopper`. Its
tools are named `mcp__chopper__*`; the agent's manual is `chopper/src/chopper/mcp/PLAYBOOK.md`.

## Where your data lives

| Path | What |
|---|---|
| `data/chopper.db` | Your Chops, versions and run history |
| `data/demo/` | Demo mode only; wiped every time `chopper.demo` starts |
| `data/chrome_profile/` | Chopper's Google Chrome profile (Chrome mode): your sign-ins for Chopper |
| `data/extension/` | The Chrome extension's connection (address and secret while it is connected) and your acceptance of its risks |
| `data/browser_profile/` | Chopper browser's logins and cookies (Chromium encrypts cookies with your Windows login) |
| `data/profile/` | Your base resume and `answers.md` (you put them there) |
| `data/resumes/` | Documents the agent made (PDF with HTML preview, or Word) |
| `data/uploads/` | Files you gave the agent through a File needed task |
| `data/vault.db` | Personal values vault (exists, but nothing can write to it yet) |
| `artifacts/` | Screenshots, failure bundles, downloads |
| `logs/` | Server and agent logs |

All of it stays on this machine and is excluded from git.

## Privacy and safety

- **No telemetry.** Every opt-out switch of the SDKs and tools Chopper uses is forced on (`core/privacy.py`), and the
  browser is open-source Chromium, measured to contact nothing but DNS while idle.
- **Redaction.** Names, emails, phone numbers and similar values in tool results become placeholders like
  `{{PERSON_1}}` before the agent sees them. Words the agent already has are not masked back to it: names you write in the
  chat or the agent passes into a tool (a search, a name to type). Your vault values and passwords are always masked.
  What you type into the chat goes to the model as written.
- **The agent's model calls** go to that CLI's provider (Anthropic) under your own plan; that is the agent working, not telemetry.
- **Approvals.** Installs, admin actions and deleting files need your explicit OK; the agent must ask you first.
  Sending, buying, posting, deleting or confirming in a browser or app waits for your click in the Chopper app; the
  agent cannot approve it. Trusted sites for the form-sending check: `CHOPPER_GUARD_TRUSTED_SITES`; the risky-word list:
  `CHOPPER_GUARD_RISKY_WORDS`; turn guardrails off (not recommended): `CHOPPER_GUARD_ENABLED=false`.
- A hidden desktop keeps windows off your screen; it is **not** a security sandbox.

### Letting the agent see a page
Chopper normally gives the agent text with names hidden. For a chart, a design or a photo it can ask to see the page. A card shows
the site and the reason: **Allow for this job** (all its windows, until the job is done), **Always allow** that site, or **Don't allow**. A picture
cannot hide names, photos or messages, and it goes to the agent's AI service. Password fields are blacked out. To take back an
"always", click **Browser** at the bottom of the app and press **Remove**.

## Costs

The chat shows what each turn cost and the total used, in dollars at API prices as the agent reports them (on a plan
this is a measure of use, not a bill). Each chat has a $5 budget and each background agent $2
(`CHOPPER_AGENT_CHAT_BUDGET_USD`, `CHOPPER_AGENT_WORKER_BUDGET_USD`; 0 = no budget). You get a notice at 10, 20, 30 and
40 %. Past 50 % and 100 % the agent pauses: your next message waits under "Tasks for you" until you Approve (it goes on;
past 100 % with a new budget) or Reject (the message is dropped). A turn already running is not cut short.

Replays cost nothing: no model calls. Agent turns (building, repairing, chatting) use your plan with the agent's provider: they
count against your usage allowance. `CHOPPER_AGENT_MODEL` picks the model; a full demo take used
about $0.27 at API prices.

## Known limits

- Every task gets its own browser window, all logged in through the one profile in `data/browser_profile`, so browser
  Chops run in parallel. The Chopper process that opened the shared browser first owns it: closing that Chopper (say,
  VS Code) closes the other Chopper's browser windows too; they reopen on their next step but that task's page is lost.
- Chopper's browser windows are real Chromium windows, minimized on your taskbar; clicking in one while the agent works
  can confuse the agent. A headless mode for the app is planned for later.
- Modern Notepad keeps and reopens old windows, so Chopper's checks use the test app instead.
- Redaction misses some names written alone (for example Indian first names without a sentence around them).
- Web search (`web_search`) tries Bing, Google, Yandex, Brave, Mojeek and DuckDuckGo in that order and skips any that
  shows a bot check; in the real window Bing, Brave and DuckDuckGo answer, the others ask for a captcha. Names and places in results come back as placeholders,
  except the ones you or the agent already used.
- Real websites were checked with Edge; since the switch to Chromium only local pages are re-checked.

## Troubleshooting

- **New tools missing in the agent**: `/mcp`, then reconnect `chopper`.
- **Port 8765 already in use**: set `CHOPPER_VIEWER_PORT` to another port before starting.
- **Old Notepad windows with test text**: close them without saving.
- **The agent says "working…" for a long time**: wait (a repair takes 30-60 s) or press **Stop**.
- **The agent stops answering**: you may have reached your plan's usage limit; it resets after a few hours.
