"""Central Chopper settings (env-overridable, CHOPPER_* names)."""
from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .paths import DATA_DIR


class DiscoverySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_")

    find_page_size: int = 5
    find_perfect_stop: int = 3
    find_max_nodes: int = 6000
    find_timeout_s: float = 10.0
    find_virtual_cap: int = 400
    find_path_tail: int = 5
    find_near_limit: int = 5
    label_chars: int = 40  # element name shown in a path/outline label, cut after redaction
    label_raw_chars: int = 400  # name sent to the redactor; must exceed label_chars so the cut never splits a name
    label_beside_max_chars: int = 80  # words in front of a nameless text field count as its label up to this length
    label_beside_levels: int = 3  # and this many boxes further out in the page
    tree_outline_max_depth: int = 6
    tree_outline_max_nodes: int = 300


class BrowserSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_BROWSER_")

    # "" = Playwright's open-source Chromium (`playwright install chromium`): no vendor services, measured silent;
    # "msedge" keeps 1 Office 365 connection per start that no switch stops (core/privacy.py, 2026-10-31)
    channel: str = ""
    # A real window (2026-11-01): headless was answered with bot checks; minimized it keeps drawing and does not take focus
    headless: bool = False
    start_minimized: bool = True
    one_window_per_site: bool = True  # an agent's second window on a site needs a reason; else the open one is used
    persistent: bool = True  # keep logins and solved captchas across runs; false = fresh temporary profile (probes)
    # "chrome" (user decision 2026-11-04): the shared browser is the user's installed Google Chrome, started by Chopper
    # as a normal Chrome on its own profile and attached over CDP, so "Sign in with Google" works. Google's browser
    # telemetry is on in this mode (the Chopper app says so). "chromium": Playwright's private Chromium, nothing leaves.
    mode: Literal["chromium", "chrome"] = "chrome"
    # B25: when Chopper's Chrome extension is connected, windows are tabs in the user's own Chrome; else `mode` applies
    extension: bool = True
    extension_ids: tuple[str, ...] = ()  # further ids allowed to start the bridge
    wait_timeout_s: float = 30.0  # browser_wait default and most
    wait_max_s: float = 300.0
    wait_poll_s: float = 0.25
    moved_chars: int = 120  # when browser_wait gives up: how much of the text around the last change it names
    quiet_s: float = 2.0  # browser_wait without text: unchanged this long = finished
    counter_ticks: int = 3  # browser_wait without text: from then on a change of digits only is a running counter, not news
    copy_idle_s: float = 60.0  # browser_copy_text gives up when nothing (new) shows for this long; wait_max_s in all
    chrome_path: str = ""  # "" = the standard places
    chrome_standard_paths: tuple[str, ...] = (*(rf"{d}\Google\Chrome\Application\chrome.exe" for d in (
        "%ProgramFiles%", "%ProgramFiles(x86)%", "%LocalAppData%")),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/usr/bin/google-chrome", "/opt/google/chrome/chrome")
    chrome_profile_dir: str = ""  # "" = data/chrome_profile (never the user's everyday Chrome profile)
    profile_dir: str = ""  # "" = data/browser_profile
    answer_timeout_s: float = 15.0  # how long the running browser may take to answer on a busy computer before it counts as gone
    start_timeout_s: float = 60.0  # how long a browser that was just started may take to answer
    plain_start_s: float = 15.0  # how long the uncontrolled sign-in Chrome may take to start
    owner_pump_s: float = 0.5  # how often the shared browser's owner reads its connection's events
    action_timeout_ms: int = 15000
    nav_timeout_ms: int = 30000
    op_timeout_s: float = 90.0
    close_stuck_s: float = 5.0  # closing a window whose last call never ended waits this long for its thread
    wait_until: Literal["load", "domcontentloaded", "networkidle", "commit"] = "load"
    slow_parts_ms: int = 15000  # once a page's content is there, its images and ads get at most this long
    load_look_ms: int = 1000  # while a page loads, its live picture is drawn this often
    empty_page_ms: int = 4000  # a page that opened with nothing on it gets this long to show something
    settle_ms: int = 500  # after an action the page gets at most this long to settle ...
    quiet_ms: int = 150  # ... and less when nothing changed for this long and nothing is loading
    look_margin_px: int = 120  # how much of the page around a button the question's picture shows (half of it above and below)
    new_tab_wait_s: float = 8.0  # after a click on a link that opens a new tab, the tab gets this long to appear
    allowed_schemes: tuple[str, ...] = ("http", "https")
    # Only with channel "msedge": Edge's own services and telemetry, seen in a 30 s idle capture (2026-10-31) plus its
    # known diagnostic endpoints, resolved as "not found" in Chopper's browser. Opening these sites then needs removing them.
    edge_block_hosts: tuple[str, ...] = ("edge.microsoft.com", "www.bing.com", "substrate.office.com", "mss.office.com",
                                    "edge-consumer-static.azureedge.net", "*.events.data.microsoft.com",
                                    "browser.events.data.msn.com", "config.edge.skype.com", "*.smartscreen.microsoft.com")
    live_fps: float = 1.0  # frames/s written for the Chopper app while someone looks at it; 0 = off
    live_watch_s: float = 5.0  # nobody has looked for this long: no more frames until someone does
    read_max_chars: int = 4000  # browser_read_text limit per call; longer text is read in pages via offset
    picture_quality: int = 70  # browser_screenshot: JPEG quality of the picture the agent gets
    picture_sites_file: str = ""  # "" = data/page_pictures.json: sites the user always allows pictures of
    teach_window: str = "teach"  # teach mode (B15): the window the user works in while Chopper watches
    teach_snapshot_s: float = 0.5  # how often the page's elements are re-read while teaching (fallback for clicks that navigate)
    teach_nav_gap_s: float = 3.0  # a page load this long after the last click/Enter counts as the user typing a URL

    def find_chrome(self) -> str | None:
        paths = [self.chrome_path] if self.chrome_path else map(os.path.expandvars, self.chrome_standard_paths)
        return next((p for p in paths if Path(p).is_file()), None)

    @model_validator(mode="after")
    def _no_chrome(self):
        if "mode" not in self.model_fields_set and self.find_chrome() is None:
            self.mode = "chromium"  # the default needs Google Chrome; an explicit choice still fails loudly
        if "headless" not in self.model_fields_set and sys.platform == "linux" and not (
                os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            self.headless = True  # a server without a screen: no window can open
        return self


_ENGINES = {  # url gets the quoted query; item/link/title/snippet are CSS selectors on the result page (2026-10-31)
    "bing": {"url": "https://www.bing.com/search?q={q}", "item": "li.b_algo", "link": "h2 a", "snippet": ".b_caption p, p"},
    "google": {"url": "https://www.google.com/search?q={q}&hl=en", "item": "#search div.g, #search div.MjjYud",
               "link": "a:has(h3)", "title": "h3", "snippet": ".VwiC3b"},
    "yandex": {"url": "https://yandex.com/search/?text={q}", "item": "li.serp-item", "link": "a.OrganicTitle-Link, h2 a",
               "title": "h2", "snippet": ".OrganicTextContentSpan, .text-container"},
    "brave": {"url": "https://search.brave.com/search?q={q}&source=web", "item": ".snippet[data-type=web]",
              "link": "a.l1, a", "title": ".title", "snippet": ".generic-snippet, .snippet-description"},
    "mojeek": {"url": "https://www.mojeek.com/search?q={q}", "item": "ul.results-standard li", "link": "a.title",
               "snippet": "p.s"},
    "duckduckgo": {"url": "https://html.duckduckgo.com/html/?q={q}", "item": ".result.results_links", "link": "a.result__a",
                   "snippet": ".result__snippet"},
}


class SearchSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_SEARCH_")

    # tried in order; an engine that shows a bot check or no results is skipped (never bypassed). duckduckgo is the fallback
    order: tuple[str, ...] = ("bing", "google", "yandex", "brave", "mojeek", "duckduckgo")
    engines: dict[str, dict[str, str]] = _ENGINES
    block_markers: tuple[str, ...] = ("captcha", "unusual traffic", "/sorry/", "not a robot", "are you a robot",
                                      "verify you are human", "consent.google", "bots use duckduckgo", "anomaly",
                                      "automated queries", "403 - forbidden", "if this persists")
    block_titles: tuple[str, ...] = ("just a moment", "access denied", "attention required")  # how the title of a refusal begins
    max_results: int = 8
    result_wait_ms: int = 5000  # wait for the result list (engines redirect once, e.g. Bing's rdr=1)
    wikipedia_lang: str = "en"
    wikipedia_timeout_s: float = 15.0
    # Wikimedia's API policy asks for an identifying User-Agent
    user_agent: str = "Chopper/0.1 (personal local automation tool)"


class TasksSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_TASKS_")

    poll_s: float = 0.5  # a decision that could not be read or checked yet: try again after this long
    recheck_s: float = 30.0  # changes wake Chopper up (core/changes.py); it looks by itself only this often, in case one was missed
    open_viewer: bool = True  # start and open the Chopper app when a task appears and it is not running
    wait_max_s: float = 600.0  # longest wait_for_user_tasks call
    lapsed_notice_s: float = 600.0  # the Chopper app shows "not done, the screen changed" this long unless dismissed


class ProfileSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_PROFILE_")

    profile_dir: str = ""  # "" = data/profile: the user's base resume and answers.md
    resumes_dir: str = ""  # "" = data/resumes: documents made by make_document
    files_dir: str = ""  # "" = data/files: text files written by save_text
    sheet_max_mb: int = 100  # an Excel file unpacked; larger ones are refused
    uploads_dir: str = ""  # "" = data/uploads: files the user handed over through a "file" task
    upload_max_mb: float = 15.0
    refused_types: tuple[str, ...] = (".exe", ".msi", ".com", ".scr", ".lnk")  # programs; every other file is taken
    image_max_px: int = 1568  # a picture file goes to the agent no larger than this on its longer side
    extra_upload_dirs: tuple[str, ...] = ()  # more folders browser_upload may take files from
    read_max_chars: int = 12000
    page_format: str = "A4"


class GuardSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_GUARD_")

    enabled: bool = True
    # a click/invoke on an element whose name contains one of these (whole words, any case) needs the user's approval
    risky_words: tuple[str, ...] = ("submit", "send", "pay", "buy", "purchase", "order", "checkout", "check out",
                                    "confirm", "delete", "remove", "post", "publish", "apply", "sign up", "register",
                                    "transfer", "book", "subscribe", "unsubscribe", "accept", "agree", "share",
                                    "reply", "comment", "connect", "follow", "invite", "save changes", "place order")
    # whole button names that only open or move through a form (LinkedIn Easy Apply's steps): not held
    safe_names: tuple[str, ...] = ("easy apply", "apply now", "next", "continue", "review", "back", "previous",
                                   "start application")
    search_names: tuple[str, ...] = ("search", "find", "search forms", "search site", "find results")  # the button of a form that only looks something up
    approve_timeout_s: float = 600.0  # a replay waits this long for an approval, then stops safely
    network_backstop: bool = True  # block a form sent by a page (non-GET navigation) that no approval covered
    trusted_sites: tuple[str, ...] = ()  # hosts whose form sends the backstop lets through, e.g. "duckduckgo.com"
    tracker_sends: tuple[str, ...] = ("www.facebook.com/tr",)  # hidden forms of ad trackers: always blocked, never asked about
    link_words: int = 8  # a link with a longer text is a whole product box: a risky word somewhere in it does not count
    allow_s: float = 10.0  # after an approved action, its own form send is let through for this long


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_AGENT_")

    id: str = "agent-cli"  # adapter id stored in run.agent / agent_assist.agent / repair.proposed_by
    adapter: str = "agent-cli"  # the AI a chat starts with: "agent-cli", "stub" or an id in agent/catalog.py
    commands: dict[str, str] = {}  # AI id -> its program, for one that is not on PATH
    own_tool_grace_s: float = 2.0  # an AI's own tool that says it runs: this long to turn out refused, then the AI is stopped
    start_timeout_s: float = 180.0  # an AI's start, with Chopper's tools, and the opening of its conversation (129 s seen on a busy PC)
    sign_in_timeout_s: float = 600.0  # the user signs in to an AI in the browser
    stop_wait_s: float = 20.0  # an AI's process gets this long to end by itself
    cli_name: str = "Claude Code"  # how the default agent CLI is called in the chat's list of AIs
    cli: str = ""  # agent CLI executable; "" = found on PATH, else the newest VS Code extension's bundled one
    model: str = "sonnet"  # hosted agent model ("" = the CLI's default); the default keeps chat turns light
    fast_effort: str = "low"  # how much the agent CLI thinks in a chat set to Fast; Careful = the CLI's own default
    allowed_tools: str = "mcp__chopper__*"  # the hosted agent gets Chopper's tools only, no shell or file tools
    mcp_config: str = ""  # "" = data/agent/mcp.json, written at each start: this Chopper's own MCP server
    max_chats: int = 3  # chat tabs in the Chopper app, each its own agent process (user decision 2026-11-07)
    max_workers: int = 3  # background worker agents running at once; more queue (user decision 2026-11-04)
    # usage at API prices as the agent CLI reports it; 0 = no budget. At a pause the next turn waits for the user (B24)
    chat_budget_usd: float = Field(5.0, ge=0)
    worker_budget_usd: float = Field(2.0, ge=0)  # at most; a chat's workers share what is left of the chat's budget
    worker_restarts: int = 1  # a worker whose process died is started again this often and goes on from its findings
    worker_keep_days: float = 3.0  # states and findings of ended workers are deleted after this
    ipc: tuple[str, ...] = Field(("file",), min_length=1)  # how agents exchange them (core/agent_ipc.py): all are written, the first is read
    worker_min_usd: float = Field(0.1, ge=0)  # with a smaller share a worker is not started
    budget_notices: tuple[int, ...] = (10, 20, 30, 40)  # percent of the budget
    budget_pauses: tuple[int, ...] = Field((50, 100), min_length=1)
    stub_cost_usd: float = 0.0  # stub adapter only: what a turn reports as its cost
    stub_delay_s: float = 0.0  # stub adapter only: seconds a reply takes (probes simulate a working agent)
    known_terms_file: str = ""  # "" = data/agent/known_terms.txt: the user's chat lines, read by the hosted agent's MCP server


class RepairSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_REPAIR_")

    hold_s: float = 300.0  # how long a failed run stays open for a repair to resume it; 0 = clean up at once


class ReplaySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_REPLAY_")

    element_wait_s: float = 10.0  # a page gets this long to show a recorded element
    max_parallel: int = 4  # replay_many runs at most this many Chops at once
    max_waiting: int = 20  # browser runs of a batch that wait for the user do not count above; at most this many are open in all
    form_max_rows: int = 50  # rows of one start of the app's Run form
    directions_max_chars: int = 2000  # the user's directions for one Chop
    job_max_steps: int = 300  # a longer job cannot be offered as a Chop when it ends


class PacksSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_PACKS_")

    dirs: tuple[Path, ...] = ()  # extra pack folders (an enterprise's own); a pack here wins over a built-in one
    answers_dir: Path | None = None  # cached ask answers per pack; None = data/packs
    foreach_max: int = 50  # a foreach runs at most this many items


class ScreensSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_SCREENS_")

    # user decision 2026-11-06: a hidden desktop or browser window an agent is done with (end_session, browser_close,
    # its process exiting) stays open in the Chopper app until the user closes it with its x; false = close at once
    handover: bool = True
    empty_exit_s: float = 5.0  # a handed-over desktop whose windows are all gone closes itself after this long
    handoff_grace_s: float = 5.0  # launch_app: the launcher exited and no window here after this long -> stop waiting
    app_memory_file: Path = DATA_DIR / "app_launch.json"  # apps seen opening on the live screen instead of a hidden desktop
    live_esc_window_s: float = 1.0  # live screen: two real Esc presses within this long stop Chopper
    live_quiet_s: float = 2.0  # live screen: the user's input this soon after start or resume does not pause
    live_pause_look_s: float = 0.25  # live screen: while paused, how often to look whether the user pressed the continue keys


@lru_cache
def packs_settings() -> PacksSettings:
    return PacksSettings()


@lru_cache
def screens_settings() -> ScreensSettings:
    return ScreensSettings()


@lru_cache
def replay_settings() -> ReplaySettings:
    return ReplaySettings()


@lru_cache
def discovery_settings() -> DiscoverySettings:
    return DiscoverySettings()


@lru_cache
def browser_settings() -> BrowserSettings:
    return BrowserSettings()


@lru_cache
def search_settings() -> SearchSettings:
    return SearchSettings()


@lru_cache
def tasks_settings() -> TasksSettings:
    return TasksSettings()


@lru_cache
def profile_settings() -> ProfileSettings:
    return ProfileSettings()


@lru_cache
def guard_settings() -> GuardSettings:
    return GuardSettings()


@lru_cache
def agent_settings() -> AgentSettings:
    return AgentSettings()


@lru_cache
def repair_settings() -> RepairSettings:
    return RepairSettings()


class FirstRunSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHOPPER_FIRST_RUN_", protected_namespaces=())

    model_url: str = ("https://github.com/explosion/spacy-models/releases/download/en_core_web_lg-3.8.0/"
                      "en_core_web_lg-3.8.0-py3-none-any.whl")
    model_sha256: str = "293e9547a655b25499198ab15a525b05b9407a75f10255e405e8c3854329ab63"
    timeout_s: float = 30.0  # without any data arriving
    other_wait_s: float = 3600.0  # while another Chopper process downloads the same


@lru_cache
def first_run_settings() -> FirstRunSettings:
    return FirstRunSettings()
