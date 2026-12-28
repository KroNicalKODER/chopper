from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ....core.errors import Code
from ....core.result import EVIDENCE_UNPROVEN, EVIDENCE_VERIFIED, err, ok
from ..winapi import capture


def screenshot(params: dict[str, Any]) -> dict[str, Any]:
    hwnd = params.get("hwnd")
    if not isinstance(hwnd, int):
        return err(Code.CAPTURE, "hwnd must be an integer")

    run_dir = Path(params.get("run_dir") or ".")
    name = Path(params.get("name") or f"window_{hwnd}_{time.strftime('%H%M%S')}").name  # no paths out of run_dir
    name = name if Path(name).suffix.lower() == ".png" else f"{name}.png"
    info = capture.capture_window(hwnd, run_dir / name)

    if info["blank"]:
        return err(
            Code.CAPTURE,
            "PrintWindow succeeded but the captured frame is a single flat colour",
            info,
            evidence=[info["path"]],
            evidence_level=EVIDENCE_UNPROVEN,
            resolved_by="print_window",
        )

    return ok(
        info,
        evidence=[info["path"]],
        evidence_level=EVIDENCE_VERIFIED,
        resolved_by="print_window",
    )
