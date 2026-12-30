"""The Chopper app tells its page what changed, over one open connection (GET /api/events, server-sent events).

Whoever changes something says so: every Chopper process writes its tasks, windows, runs and steps to files or touches one, and a
watcher on those folders names the topic that may have changed; chats, Teach and ending programs call poke() themselves. The
topic's state is then built once and sent only if it differs from what was sent last. A look at everything every PUSH_LOOK_S
catches what nobody told and notes it in logs/missed_signals.log. With no page open nothing is looked at.
"""
from __future__ import annotations

import json
import math
import queue
import sys
import threading
import time
from typing import Any, Callable, Iterable

from ..core.paths import LOGS_DIR
from . import settings

State = Callable[[], Any]  # a topic's current state
News = Callable[[], Iterable[Any]]  # messages to send as they are (chat lines, new pictures)


class Hub:
    def __init__(self, state: dict[str, State], news: dict[str, News], soon: Callable[[], Iterable[str]]) -> None:
        self.state, self.news, self.soon = state, news, soon  # soon: see look_in
        self._soon = math.inf
        self._cond = threading.Condition()
        self._dirty: set[str] = set()
        self._last: dict[str, str] = {}
        self._pages: list[queue.Queue[str]] = []

    def subscribe(self) -> queue.Queue[str]:
        """A new page gets every topic's state first."""
        q: queue.Queue[str] = queue.Queue(maxsize=settings.PUSH_QUEUE)
        with self._cond:
            self._pages.append(q)
            self._last.clear()
            self._dirty |= {*self.state, *self.news}
            self._cond.notify()
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._cond:
            if q in self._pages:
                self._pages.remove(q)

    def subscribed(self, q: queue.Queue[str]) -> bool:
        return q in self._pages

    def poke(self, *topics: str) -> None:
        """These may have changed."""
        with self._cond:
            self._dirty |= {t for t in topics if t in self.state or t in self.news}
            self._cond.notify()

    def look_in(self, seconds: float) -> None:
        """Ask soon() then: for what shows only by nothing happening. Called while a topic is built."""
        self._soon = min(self._soon, time.monotonic() + seconds)

    def _send(self, topic: str, text: str) -> None:
        with self._cond:
            for q in list(self._pages):
                try:
                    q.put_nowait(f"event: {topic}\ndata: {text}\n\n")
                except queue.Full:  # a page that stopped reading: it reconnects and gets everything anew
                    self._pages.remove(q)

    def _publish(self, topic: str) -> bool:
        """True: something was sent."""
        if topic in self.news:
            items = list(self.news[topic]())
            for item in items:
                self._send(topic, json.dumps(item))
            return bool(items)
        text = json.dumps(self.state[topic]())
        with self._cond:
            if self._last.get(topic) == text:
                return False
            self._last[topic] = text
        self._send(topic, text)
        return True

    def _missed(self, topic: str) -> None:
        with (LOGS_DIR / "missed_signals.log").open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {topic}\n")

    def run(self) -> None:
        due = 0.0
        while True:
            with self._cond:
                while not self._pages:
                    self._cond.wait()
                if not self._dirty:
                    self._cond.wait(max(0.0, min(due, self._soon) - time.monotonic()))
            time.sleep(settings.PUSH_GATHER_S)  # one step often touches several files
            if time.monotonic() >= self._soon:
                self._soon = math.inf
                self.poke(*self.soon())
            with self._cond:
                told, self._dirty = self._dirty, set()
            topics = set(told)
            if time.monotonic() >= due:
                due = time.monotonic() + settings.PUSH_LOOK_S
                topics |= {*self.state, *self.news}
            for topic in sorted(topics, key=lambda t: t != "tasks"):  # what waits for the user goes first
                try:
                    if self._publish(topic) and topic not in told:
                        self._missed(topic)
                except Exception as exc:  # one topic must not silence the others; the next look tries again
                    print(f"push: {topic} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
