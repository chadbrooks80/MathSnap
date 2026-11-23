"""Thread-safe fan-out of state-change events to SSE subscribers.

Also tracks which MathSnap pages are connected, which is the readiness guard
for starting a capture: no connected page -> no screenshot, no Claude call.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Subscriber:
    id: int
    queue: asyncio.Queue
    loop: asyncio.AbstractEventLoop
    lastSeen: float = field(default_factory=time.monotonic)


class EventBroker:
    def __init__(self, stale_seconds: float = 45.0, clock=time.monotonic):
        self._subs: dict[int, Subscriber] = {}
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self.stale_seconds = stale_seconds
        self._clock = clock
        self.published: list[tuple[str, dict]] = []  # recent history, for tests/diagnostics

    def subscribe(self) -> Subscriber:
        sub = Subscriber(next(self._ids), asyncio.Queue(maxsize=100), asyncio.get_running_loop(), self._clock())
        with self._lock:
            self._subs[sub.id] = sub
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.pop(sub.id, None)

    def touch(self, sub: Subscriber) -> None:
        sub.lastSeen = self._clock()

    def connected_clients(self) -> int:
        now = self._clock()
        with self._lock:
            return sum(1 for s in self._subs.values() if now - s.lastSeen <= self.stale_seconds)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        """Safe to call from any thread."""
        with self._lock:
            subs = list(self._subs.values())
            self.published.append((event, data))
            del self.published[:-200]
        for sub in subs:
            try:
                sub.loop.call_soon_threadsafe(self._put, sub, event, data)
            except RuntimeError:  # loop closed
                self.unsubscribe(sub)

    @staticmethod
    def _put(sub: Subscriber, event: str, data: dict) -> None:
        try:
            sub.queue.put_nowait((event, data))
        except asyncio.QueueFull:
            pass  # client is hopelessly behind; it re-syncs from /api/state anyway


def format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
