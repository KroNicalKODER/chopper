"""How the steps of a Chop hand things on (DB.md D45), whichever AI made it: a command gets its data from Chopper by name
(run_command data) and hands its result back by name (keep_as); files go into the run's own folder. Nobody searches folders.

Whoever breaks this never runs beside another run of the same Chop; whoever keeps it does once Chopper has proven it:
after two runs with different values their commands are run again side by side and must print the same as before."""
from __future__ import annotations

import logging
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core import clips
from ..db.store import ChopStore, StepSpec, VersionView
from ..surfaces.terminal import runner

log = logging.getLogger(__name__)

BROKEN = ("a command that comes after save_text must get the text from Chopper: run_command(data={\"page\": \"{{copied:<name>}}\"}) puts it on the "
          "program's stdin as JSON; a program that looks for the file itself takes another run's. Pass data (leave out save_text if only "
          "the command needed the file), or run a command that needs no saved text before save_text")


def broken(steps: list[tuple[str, dict[str, Any]]]) -> str | None:
    """steps: (action, inputs). What a Chop may not do, or None."""
    saved = False
    for action, inputs in steps:
        if action == "run_command" and saved and not inputs.get("data"):
            return BROKEN
        saved = saved or action == "save_text"
    return None


def of(steps: list[StepSpec]) -> list[tuple[str, dict[str, Any]]]:
    return [(s.action, s.inputs) for s in steps]


def one_at_a_time(view: VersionView) -> str | None:
    """Why runs of this version may not work side by side yet; None = they may."""
    if broken(of(view.steps)):
        return "its command looks for the saved file itself and could take another run's; record it again with run_command(data=...)"
    given = [s.inputs for s in view.steps if s.action == "run_command" and s.inputs.get("data")]
    if not given or view.side_by_side:
        return None
    if not all(i.get("repeatable") and i.get("keep_as") for i in given):
        return "its command was not recorded with repeatable=true and keep_as, so Chopper cannot test it"
    return "not proven yet: Chopper tests it by itself after two good runs with different values"


@dataclass
class Ran:
    """One command of a finished run, enough to run it again."""
    args: dict[str, Any]
    clips: dict[str, str]
    printed: str


def note(args: dict[str, Any], texts: dict[str, str], folder: Path) -> Ran:
    return Ran(dict(args), dict(texts), texts[args["keep_as"]].replace(str(folder), clips.FOLDER))


_last: dict[str, dict[str, Ran]] = {}  # version -> the commands of its last good run
_lock = threading.Lock()


def finished(store: ChopStore, view: VersionView, ran: dict[str, Ran]) -> None:
    """A run of the version went well: with an earlier one of other values, test the two side by side."""
    if not ran or view.side_by_side or one_at_a_time(view) is None or broken(of(view.steps)):
        return
    if not all(r.args.get("repeatable") for r in ran.values()):
        return
    with _lock:
        before = _last.get(view.version_id)
        _last[view.version_id] = ran
    # equal results prove nothing: a mix-up would not show
    if not before or before.keys() != ran.keys() or any(before[k].printed == ran[k].printed for k in ran):
        return
    good = all(_same(before[k], ran[k]) for k in ran)
    log.info("side by side test of %s: %s", view.version_id, "same results" if good else "different results")
    if good:
        store.set_side_by_side(view.version_id)
        with _lock:
            _last.pop(view.version_id, None)


def _again(ran: Ran) -> bool:
    folder = Path(tempfile.mkdtemp(prefix="chopper_test_"))
    texts = dict(ran.clips)
    texts.pop(ran.args["keep_as"], None)
    token = clips.use(texts, folder)
    try:
        args = {k: v for k, v in ran.args.items() if k != "repeatable"}
        return bool(runner.run_command(**args)["ok"]) and note(ran.args, texts, folder).printed == ran.printed  # one that needs approval is refused here
    finally:
        clips.reset(token)
        shutil.rmtree(folder, ignore_errors=True)


def _same(a: Ran, b: Ran) -> bool:
    with ThreadPoolExecutor(max_workers=2) as pool:
        return all(list(pool.map(_again, (a, b))))


if __name__ == "__main__":
    save, bad, fine = ("save_text", {}), ("run_command", {"argv": ["x"]}), ("run_command", {"argv": ["x"], "data": {"a": "{{copied:a}}"}})
    assert broken([save, bad]) and not broken([bad, save]) and not broken([save, fine])
    print("contract self-check: PASS")
