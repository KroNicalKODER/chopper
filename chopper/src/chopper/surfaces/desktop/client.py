from __future__ import annotations

import itertools
import queue
import threading
from typing import Any

from ...core.errors import ChopperError, Code
from . import ipc
from .protocol import Op, request
from .winapi.process import PipedProcess

DEFAULT_TIMEOUT = 60.0
ENDED = "the desktop session has ended (the user may have closed this screen); start a new session"
HANDSHAKE_TIMEOUT = 30.0


class WorkerClient:
    """Request/response over the worker's pipes, with per-request timeouts.

    A reader thread drains stdout so a blocking pipe read can never wedge the
    caller past its timeout.
    """

    def __init__(self, proc: PipedProcess) -> None:
        self._proc = proc
        self._ids = itertools.count(1)
        self._inbox: queue.Queue[dict[str, Any] | BaseException | None] = queue.Queue()
        self._lock = threading.Lock()
        self.handshake: dict[str, Any] | None = None
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()

    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def process_handle(self) -> int:
        return self._proc.process_handle

    def _drain(self) -> None:
        try:
            while True:
                message = ipc.read_message(self._proc.stdout)
                if message is None:
                    break
                self._inbox.put(message)
        except BaseException as exc:  # surfaced to the next caller
            self._inbox.put(exc)
        finally:
            self._inbox.put(None)

    def _next(self, timeout: float) -> dict[str, Any]:
        try:
            item = self._inbox.get(timeout=timeout)
        except queue.Empty:
            raise ChopperError(
                Code.TIMEOUT, f"worker did not answer within {timeout}s", pid=self._proc.pid
            ) from None
        if item is None:
            raise ChopperError(Code.SESSION, ENDED, pid=self._proc.pid)
        if isinstance(item, BaseException):
            raise ChopperError(
                Code.PROTOCOL, f"worker stream error: {type(item).__name__}: {item}"
            )
        return item

    def await_handshake(self, timeout: float = HANDSHAKE_TIMEOUT) -> dict[str, Any]:
        message = self._next(timeout)
        if message.get("type") != "handshake":
            raise ChopperError(Code.PROTOCOL, "first worker message was not a handshake")
        self.handshake = message
        if not message.get("ok"):
            raise ChopperError(
                Code.DESKTOP,
                message.get("detail") or "worker failed desktop verification",
                actual_desktop=message.get("actual_desktop"),
                expected_desktop=message.get("expected_desktop"),
            )
        return message

    def call(
        self, op: str, params: dict[str, Any] | None = None, timeout: float = DEFAULT_TIMEOUT
    ) -> dict[str, Any]:
        with self._lock:
            req_id = f"s{next(self._ids)}"
            try:
                ipc.write_message(self._proc.stdin, request(req_id, op, params))
            except OSError as exc:
                raise ChopperError(
                    Code.SESSION, ENDED, pid=self._proc.pid, cause=str(exc)
                ) from exc
            while True:
                message = self._next(timeout)
                if message.get("id") == req_id:
                    return message.get("result") or {}
                # Drop late replies from a timed-out earlier request.

    def shutdown(self, timeout: float = 15.0) -> dict[str, Any]:
        try:
            return self.call(Op.SHUTDOWN, {}, timeout=timeout)
        except ChopperError as exc:
            return exc.as_error()

    def close_input(self) -> None:
        try:
            self._proc.stdin.close()
        except Exception:
            pass

    def close(self) -> None:
        for stream in (self._proc.stdin, self._proc.stdout):
            try:
                stream.close()
            except Exception:
                pass
