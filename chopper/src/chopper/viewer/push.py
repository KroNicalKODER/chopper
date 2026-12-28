"""The Chopper app tells its page what changed, over one open connection (GET /api/events, server-sent events).

Most news comes from Windows itself: every Chopper process writes its tasks, windows, runs and steps to files, and a watcher
on those folders names the topic that may have changed. The topic's state is then built once and sent only if it differs from
what was sent last. A light look once a second covers what has no file (desktops, chats, Teach, the database's version). With
no page open nothing is looked at.
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
from typing import Any, Callable, Iterable

from . import settings

State = Callable[[], Any]  # a topic's current state
News = Callable[[], Iterable[Any]]  # messages to send as they are (chat lines, new pictures)


class Hub:
    def __init__(self, state: dict[str, State], news: dict[str, News], look: Callable[[int], Iterable[str]]) -> None:
        self.state, self.news, self.look = state, news, look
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

    def _send(self, topic: str, text: str) -> None:
        with self._cond:
            for q in list(self._pages):
                try:
                    q.put_nowait(f"event: {topic}\ndata: {text}\n\n")
                except queue.Full:  # a page that stopped reading: it reconnects and gets everything anew
                    self._pages.remove(q)

    def _publish(self, topic: str) -> None:
        if topic in self.news:
            for item in self.news[topic]():
                self._send(topic, json.dumps(item))
            return
        text = json.dumps(self.state[topic]())
        with self._cond:
            if self._last.get(topic) == text:
                return
            self._last[topic] = text
        self._send(topic, text)

    def run(self) -> None:
        looks, due = 0, 0.0
        while True:
            with self._cond:
                while not self._pages:
                    self._cond.wait()
                if not self._dirty:
                    self._cond.wait(max(0.0, due - time.monotonic()))
            time.sleep(settings.PUSH_GATHER_S)  # one step often touches several files
            if time.monotonic() >= due:
                due = time.monotonic() + settings.PUSH_LOOK_S
                looks += 1
                try:
                    self.poke(*self.look(looks))
                except Exception as exc:
                    print(f"push: look failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            with self._cond:
                topics, self._dirty = self._dirty, set()
            for topic in sorted(topics, key=lambda t: t != "tasks"):  # what waits for the user goes first
                try:
                    self._publish(topic)
                except Exception as exc:  # one topic must not silence the others; the next look tries again
                    print(f"push: {topic} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
