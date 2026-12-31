"""Terminal MCP tools."""
from __future__ import annotations

from contextvars import copy_context
from typing import Any

from ..core.paths import DOWNLOADS_DIR
from ..core.errors import Code
from ..core.result import err, ok
from ..surfaces.terminal import files, policy, runner
from ..trajectory.record import RECORDER
from . import guarded


def register(server) -> None:
    @server.tool(
        name="run_command",
        description=(
            "Run a command as an argv list with no shell, capturing exit code, stdout and "
            "stderr (redacted and truncated). argv must be a list, e.g. "
            "[\"python\", \"--version\"]; a single string is not accepted, which keeps "
            "shell metacharacters from being interpreted.\n"
            "Commands classified as install, elevation, deletion or system change are not "
            "run when you ask: the result is ok=false, code APPROVAL, with a task_id, and the "
            "user sees the command, its risk and the policy's reasons in the Chopper app. "
            "Only the user's Approve runs it (once); wait_for_user_tasks returns its result.\n"
            "Contract for a program that works on text you copied or saves files: give it the texts with data={\"page\": "
            "\"{{copied:page}}\"} (one JSON object on its stdin, UTF-8; it must not look for files itself), let it print its result and "
            "name that with keep_as (then {{copied:<keep_as>}} for save_text or the next command, and replays return it in "
            "data.copied), and write files only into {{run:folder}}, a folder of this run alone (pass it in argv). repeatable=true "
            "when running it twice does no harm (it sends, buys and changes nothing elsewhere): Chopper then tests it and runs "
            "the Chop side by side; without it runs go one after the other.\n"
            "Elevation warning: if a command triggers UAC, the prompt appears on the "
            "Windows secure desktop and no Chopper tool can see or dismiss it. Prefer "
            "per-user install flags for unattended runs."
        ),
    )
    def run_command(
        argv: list[str],
        cwd: str | None = None,
        timeout: float = 120.0,
        data: dict[str, str] | None = None,
        keep_as: str = "",
        repeatable: bool = False,
    ) -> dict[str, Any]:
        args = {"argv": argv, "cwd": cwd, "timeout": timeout, "data": data, "keep_as": keep_as, "repeatable": repeatable}
        if problem := RECORDER.breaks_contract("run_command", args):  # told before it runs: nothing to undo in the recording
            return err(Code.POLICY, problem)
        call = {"cwd": cwd, "timeout": timeout, "data": data, "keep_as": keep_as}
        here = copy_context()  # the user's Approve runs on another thread, with this run's texts and folder
        return guarded.ask("run_command", args, runner.run_command(argv, **call),
                           lambda: here.run(runner.run_command, argv, approved=True, **call))

    @server.tool(
        name="check_command_policy",
        description=(
            "Classify a command's risk without running it (does it need the user's approval?)."
        ),
    )
    def check_command_policy(argv: list[str]) -> dict[str, Any]:
        return ok({"argv": argv, "policy": policy.classify(argv)})

    @server.tool(
        name="wait_for_file",
        description=(
            "Wait for a file matching a glob to arrive and stop growing, then return its "
            "path and size. This is the browser-to-desktop handoff: Playwright downloads "
            f"into {DOWNLOADS_DIR}, which is where relative patterns are resolved.\n"
            "Partial-download names (.crdownload, .part, .tmp, .partial) are ignored and "
            "a file is only returned once its size is stable, so a half-written installer "
            "is never handed on."
        ),
    )
    def wait_for_file(
        pattern: str, timeout: float = 120.0, base_dir: str | None = None
    ) -> dict[str, Any]:
        return files.wait_for_file(pattern, timeout=timeout, base_dir=base_dir)

    @server.tool(
        name="cancel_running_commands",
        description="Kill every command this server still has running.",
    )
    def cancel_running_commands() -> dict[str, Any]:
        return ok({"killed": runner.cancel_running()})
