from __future__ import annotations

from typing import Any


class Code:
    DESKTOP = "DESKTOP"
    WINDOW = "WINDOW"
    UIA = "UIA"
    BROWSER = "BROWSER"
    CAPTURE = "CAPTURE"
    TIMEOUT = "TIMEOUT"
    POLICY = "POLICY"
    UNPROVEN = "UNPROVEN"
    PROTOCOL = "PROTOCOL"
    SESSION = "SESSION"
    REPLAY = "REPLAY"
    NOT_FOUND = "NOT_FOUND"
    INTERNAL = "INTERNAL"
    APPROVAL = "APPROVAL"  # a guarded action waits for the user (core/guard.py)
    PAUSED = "PAUSED"  # live screen: the user used their mouse/keyboard, Chopper waits to be told to continue


ALL_CODES = frozenset(
    v for k, v in vars(Code).items() if not k.startswith("_") and isinstance(v, str)
)


class ChopperError(Exception):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        if code not in ALL_CODES:
            raise ValueError(f"unknown error code: {code!r}")
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details

    def as_error(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


def error_from_exception(exc: BaseException, code: str = Code.INTERNAL) -> dict[str, Any]:
    if isinstance(exc, ChopperError):
        return exc.as_error()
    return {
        "code": code,
        "message": f"{type(exc).__name__}: {exc}",
        "details": {},
    }
