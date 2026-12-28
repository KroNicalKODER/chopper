"""Terminal MCP tools."""
from __future__ import annotations

from typing import Any

from ..core.paths import DOWNLOADS_DIR
from ..core.result import ok
from ..surfaces.terminal import files, policy, runner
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
            "Elevation warning: if a command triggers UAC, the prompt appears on the "
            "Windows secure desktop and no Chopper tool can see or dismiss it. Prefer "
            "per-user install flags for unattended runs."
        ),
    )
    def run_command(
        argv: list[str],
        cwd: str | None = None,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        args = {"argv": argv, "cwd": cwd, "timeout": timeout}
        return guarded.ask("run_command", args, runner.run_command(argv, cwd=cwd, timeout=timeout),
                           lambda: runner.run_command(argv, cwd=cwd, timeout=timeout, approved=True))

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
