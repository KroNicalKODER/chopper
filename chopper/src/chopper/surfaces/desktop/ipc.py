"""Newline-delimited JSON over the worker's stdin/stdout."""
from __future__ import annotations

import json
from typing import Any, BinaryIO

from ...core.errors import ChopperError, Code

MAX_LINE_BYTES = 32 * 1024 * 1024


def write_message(stream: BinaryIO, message: dict[str, Any]) -> None:
    payload = json.dumps(message, ensure_ascii=False, default=str).encode("utf-8")
    if len(payload) > MAX_LINE_BYTES:
        raise ChopperError(Code.PROTOCOL, f"message too large: {len(payload)} bytes")
    stream.write(payload + b"\n")
    stream.flush()


def read_message(stream: BinaryIO) -> dict[str, Any] | None:
    """Next message, or None at end of stream."""
    line = stream.readline()
    if not line:
        return None
    line = line.strip()
    if not line:
        return read_message(stream)
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ChopperError(
            Code.PROTOCOL, f"malformed JSONL frame: {exc}", raw=line[:512].hex()
        ) from exc
    if not isinstance(message, dict):
        raise ChopperError(Code.PROTOCOL, "JSONL frame was not a JSON object")
    return message
