from __future__ import annotations

import time
from typing import Any

from .errors import ChopperError, Code, error_from_exception

EVIDENCE_VERIFIED = "verified"
EVIDENCE_UNPROVEN = "unproven"

_FIELDS = (
    "ok",
    "data",
    "error",
    "evidence",
    "evidence_level",
    "resolved_by",
    "duration_ms",
    "run_id",
    "step_id",
)


def envelope(
    ok_: bool,
    data: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    *,
    evidence: list[str] | None = None,
    evidence_level: str | None = None,
    resolved_by: str | None = None,
    duration_ms: int | None = None,
    run_id: str | None = None,
    step_id: str | None = None,
) -> dict[str, Any]:
    return {
        "ok": bool(ok_),
        "data": data or {},
        "error": error,
        "evidence": evidence or [],
        "evidence_level": evidence_level,
        "resolved_by": resolved_by,
        "duration_ms": duration_ms,
        "run_id": run_id,
        "step_id": step_id,
    }


def ok(data: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    return envelope(True, data, None, **kw)


def err(code: str, message: str, details: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    return envelope(
        False,
        None,
        {"code": code, "message": message, "details": details or {}},
        **kw,
    )


def err_from(exc: BaseException, code: str = Code.INTERNAL, **kw: Any) -> dict[str, Any]:
    return envelope(False, None, error_from_exception(exc, code), **kw)


class Timer:
    """Wall-clock timer; `ms` is valid after exit."""

    def __init__(self) -> None:
        self._start = time.perf_counter()
        self.ms: int = 0

    def __enter__(self) -> "Timer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.ms = self.elapsed_ms()

    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._start) * 1000)


def stamp(result: dict[str, Any], **kw: Any) -> dict[str, Any]:
    """Fill envelope fields that the caller knows but the producer did not."""
    for key, value in kw.items():
        if key not in _FIELDS:
            raise KeyError(f"not an envelope field: {key!r}")
        if value is not None:
            result[key] = value
    return result


def is_envelope(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == set(_FIELDS)


if __name__ == "__main__":
    good = ok({"hello": "world"}, resolved_by="self_check", duration_ms=1)
    assert is_envelope(good) and good["ok"] and good["error"] is None
    bad = err(Code.TIMEOUT, "took too long", {"timeout_s": 5})
    assert is_envelope(bad) and not bad["ok"]
    assert bad["error"]["code"] == "TIMEOUT" and bad["data"] == {}
    boom = err_from(ChopperError(Code.UIA, "no pattern", hwnd=1), Code.UIA)
    assert boom["error"]["details"] == {"hwnd": 1}
    assert stamp(ok(), run_id="r1")["run_id"] == "r1"
    try:
        stamp(ok(), nope=1)
    except KeyError:
        pass
    else:
        raise AssertionError("stamp accepted an unknown field")
    print("result self-check: PASS")
