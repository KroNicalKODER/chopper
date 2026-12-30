"""No telemetry leaves Chopper: opt-out switches for every SDK and tool that has one, set before any of them load.

Applied in chopper/__init__.py, so every Chopper process sets them first and every child inherits them (desktop
workers, the test app, the hosted agent CLI and the MCP server it starts). Values are forced, not defaulted.
The hosted agent's model calls are the agent itself and are not telemetry; they are not blocked here.
"""
import os

NO_TELEMETRY_ENV = {
    # the hosted agent CLI's own switches: usage telemetry, Sentry error reports, bug reports, auto-updates, surveys
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_BUG_COMMAND": "1",
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY": "1",
    # Hugging Face hub / transformers (installed with the NLP stack; Chopper loads no hub model): no pings, no downloads
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    # OpenTelemetry (API only, from the MCP SDK; no exporter is installed): stay a no-op even if one appears
    "OTEL_SDK_DISABLED": "true",
    "OTEL_TRACES_EXPORTER": "none",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
    # generic convention honoured by many CLIs and SDKs
    "DO_NOT_TRACK": "1",
}

# Added to Playwright's defaults, which already disable background networking, component updates, sync, crash dumps
# and field trials, and keep metrics local (--metrics-recording-only).
# Chromium keeps only the last --disable-features, so this repeats the list of the pinned Playwright 1.64.1 (chromiumSwitches in its
# coreBundle.js; take it over again when Playwright is updated) and adds the last name.
_FEATURES_OFF = ("AvoidUnnecessaryBeforeUnloadCheckSync", "DestroyProfileOnBrowserClose", "DialMediaRouteProvider", "GlobalMediaControls",
                 "HttpsUpgrades", "LensOverlay", "MediaRouter", "PaintHolding", "ThirdPartyStoragePartitioning",
                 "BlockOriginHeaderModificationOnRedirect", "AvoidCorsURLLoaderRestartOnRedirect", "Translate", "AutoDeElevate", "OptimizationHints",
                 "NetworkTimeServiceQuerying", "AimEnabled", "msForceBrowserSignIn", "msEdgeUpdateLaunchServicesPreferredVersion",
                 "PreconnectToSearch")  # opened a connection to www.google.com at every start
_NOWHERE = "http://127.0.0.1:9"
BROWSER_ARGS = ("--disable-features=" + ",".join(_FEATURES_OFF),
                "--disable-domain-reliability", "--disable-crash-reporter", "--no-pings",
                # a minimized real window must keep rendering and running timers (live view, waits)
                "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                "--disable-background-timer-throttling",
                # QUIC binds a UDP socket on all interfaces, the only listener a real window opens (2026-11-01):
                # Windows Firewall asked the user for admin approval because of it
                "--disable-quic")

# Chopper's own Chromium only: its sign-in check and component updates (2026-12-29); websites, also Google's, are not affected.
# Google Chrome keeps its updates, and shows a warning bar for the first one. shortcut: a visible Chromium window shows that bar too
CHROMIUM_ARGS = (f"--gaia-url={_NOWHERE}", f"--component-updater=url-source={_NOWHERE}")


# Chrome mode (the user's Google Chrome, opt-in): what can be switched off without breaking Google sign-in. Metrics stay
# local, no sync, no first-run or default-browser prompts. Chrome's own services (Safe Browsing, updates) stay on.
CHROME_ARGS = ("--metrics-recording-only", "--disable-sync", "--no-first-run", "--no-default-browser-check",
               # Playwright adds these for its own Chromium; without them a minimized Chrome window gives no frame
               # (2026-11-04: screenshot timed out, 0.4 s with them)
               "--enable-features=CDPScreenshotNewSurface", "--disable-features=CalculateNativeWinOcclusion")


def apply() -> None:
    os.environ.update(NO_TELEMETRY_ENV)


def browser_args(block_hosts: tuple[str, ...]) -> list[str]:
    """Switch list for Chopper's browser; block_hosts resolve as not found (Edge's own services and telemetry)."""
    rules = ", ".join(f"MAP {h} ~NOTFOUND" for h in block_hosts)
    args = [*BROWSER_ARGS, *CHROMIUM_ARGS]
    return [*args, f"--host-resolver-rules={rules}"] if rules else args
