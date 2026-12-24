"""Server-sent events, with a heartbeat and a watchdog.

A resolver run is minutes of silence punctuated by bursts. Without a heartbeat
that silence is indistinguishable from a dead connection, and every proxy
between here and the browser will eventually decide it is the latter. So the
stream emits a comment frame on a fixed interval whether or not anything has
happened.

The watchdog is the other half of the same problem, and the obvious version of
it is wrong. Timing out on *silence* disconnects a healthy client whenever a run
goes quiet, which on a large model is most of it. And a client that has genuinely
stopped reading does not show up as silence at all: it blocks the generator at
``yield``, so the idle branch is never even reached.

What a stalled consumer actually produces is dropped frames -- the queue fills,
the producer discards the oldest, and the stream stops being a faithful record of
the run. So that is what the watchdog watches. Once frames have been lost the
stream closes and says so, and the client reconnects and refetches state rather
than quietly acting on a history with holes in it.

A run rarely publishes from the loop that serves the stream. An inline run is in
a thread-pool thread and a background run is in another process altogether. The
bus hands a frame from another thread over to the subscriber's own loop, because
an ``asyncio.Queue`` filled from outside does not wake the coroutine waiting on
it; ``app/api/redis_events.py`` brings in the frames of other processes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 15.0
WATCHDOG_SECONDS = 120.0
MAX_QUEUE = 256

#: The topic that receives every other topic's events. Operators only.
ALL_TOPICS = "*"

#: Takes a topic and a ready payload on to another process.
Forwarder = Callable[[str, dict[str, Any]], None]


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:  # no loop in this thread: a plain, synchronous caller
        return None


@dataclass(eq=False)
class Subscriber:
    topic: str
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=MAX_QUEUE))
    last_drained: float = field(default_factory=time.monotonic)
    dropped: int = 0
    #: The loop that reads ``queue``, and the only thread that may touch it.
    loop: asyncio.AbstractEventLoop | None = field(default_factory=_running_loop)

    def offer(self, payload: dict[str, Any]) -> None:
        """Queue one frame, on the subscriber's own thread.

        A full queue drops the oldest frame and counts it. Dropping is better
        than blocking: the producer is the pipeline itself, and a slow browser
        must not be able to stall a resolver run.
        """
        if self.queue.full():
            self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait(payload)


class EventBus:
    """In-process fan-out. One instance per process; topics are model or zone ids."""

    def __init__(self) -> None:
        self._subscribers: list[Subscriber] = []
        self._lock = threading.Lock()
        self._forward: Forwarder | None = None

    def forward_to(self, forward: Forwarder | None) -> None:
        """Also hand every event published here to ``forward``; ``None`` stops it.

        Only a process whose subscribers are elsewhere sets this, which means
        the worker. The API does not, so an inline run's events are delivered
        here once and never come back to it over Redis.
        """
        self._forward = forward

    def subscribe(self, topic: str) -> Subscriber:
        sub = Subscriber(topic=topic)
        with self._lock:
            self._subscribers.append(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            if sub in self._subscribers:
                self._subscribers.remove(sub)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, topic: str, event: str, data: dict[str, Any]) -> int:
        """Push to every subscriber on ``topic``, from any thread. Never blocks on one."""
        payload = {"event": event, "data": data, "ts": time.time()}
        if self._forward is not None:
            self._forward(topic, payload)
        return self.deliver(topic, payload)

    def deliver(self, topic: str, payload: dict[str, Any]) -> int:
        """Hand a payload to this process's subscribers. Returns how many took it."""
        with self._lock:
            matching = [s for s in self._subscribers if s.topic in (topic, ALL_TOPICS)]
        return sum(self._hand_over(sub, payload) for sub in matching)

    def announce(self, event: str, data: dict[str, Any]) -> int:
        """Tell every subscriber something about the stream itself, whatever its topic."""
        payload = {"event": event, "data": data, "ts": time.time()}
        with self._lock:
            everyone = list(self._subscribers)
        return sum(self._hand_over(sub, payload) for sub in everyone)

    def _hand_over(self, sub: Subscriber, payload: dict[str, Any]) -> bool:
        if sub.loop is None or sub.loop is _running_loop():
            sub.offer(payload)
            return True
        try:
            sub.loop.call_soon_threadsafe(sub.offer, payload)
        except RuntimeError:  # its loop has closed, so nothing will ever read this queue
            self.unsubscribe(sub)
            return False
        return True


BUS = EventBus()


def format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def stream(
    topic: str,
    bus: EventBus | None = None,
    heartbeat: float = HEARTBEAT_SECONDS,
    watchdog: float = WATCHDOG_SECONDS,
) -> AsyncIterator[str]:
    bus = bus or BUS
    sub = bus.subscribe(topic)
    first_drop: float | None = None
    try:
        yield format_sse("open", {"topic": topic, "heartbeat_s": heartbeat})
        while True:
            if sub.dropped:
                now = time.monotonic()
                first_drop = first_drop if first_drop is not None else now
                if now - first_drop >= watchdog:
                    yield format_sse(
                        "closing",
                        {
                            "reason": "watchdog",
                            "detail": "consumer fell behind and frames were dropped",
                            "dropped": sub.dropped,
                        },
                    )
                    return
            try:
                payload = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat)
            except TimeoutError:
                # A comment frame: keeps proxies from reaping an idle stream and
                # costs a client nothing to ignore. Silence is not a fault.
                yield ": heartbeat\n\n"
                continue
            sub.last_drained = time.monotonic()
            yield format_sse(payload["event"], {**payload["data"], "ts": payload["ts"]})
    except asyncio.CancelledError:
        raise
    finally:
        bus.unsubscribe(sub)
