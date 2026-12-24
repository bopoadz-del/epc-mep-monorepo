"""Progress events between processes, over Redis pub/sub.

A background run happens in the worker's ingest process, and the browser waiting
for it is connected to the API. The worker side publishes each event to one
channel (:class:`RedisEventPublisher`); every API process listens on it and hands
what arrives to its own bus (:class:`RedisEventRelay`).

Events are news, not state. Pub/sub keeps nothing for a listener that is away,
so neither side ever fails, delays or repeats a run because Redis is: a lost
event is logged, clients are told when some may be missing, and the model
version's ``status`` in the database stays the authority.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import redis
import redis.asyncio
from redis.exceptions import RedisError

from app.api.events import EventBus

log = logging.getLogger(__name__)

#: How long either side leaves Redis alone after it failed to answer.
RETRY_SECONDS = 5.0
#: How long one connect or one publish may take. A run publishes a few dozen
#: events and must not spend its time waiting for a Redis that has gone away.
TIMEOUT_SECONDS = 2.0
#: An idle subscription is probed this often, so a connection the network has
#: silently dropped is noticed and replaced.
PROBE_SECONDS = 15.0


class RedisEventPublisher:
    """The worker's side: an :data:`~app.api.events.Forwarder` onto the channel."""

    def __init__(self, url: str, channel: str, retry_seconds: float = RETRY_SECONDS):
        self._client = redis.Redis.from_url(
            url, socket_connect_timeout=TIMEOUT_SECONDS, socket_timeout=TIMEOUT_SECONDS
        )
        self._channel = channel
        self._retry_seconds = retry_seconds
        self._silent_until = 0.0

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        if time.monotonic() < self._silent_until:
            return
        try:
            self._client.publish(
                self._channel, json.dumps({"topic": topic, "payload": payload}, default=str)
            )
        except (RedisError, OSError) as exc:
            self._silent_until = time.monotonic() + self._retry_seconds
            log.warning(
                "progress events are being lost, retrying in %.0f s: %s", self._retry_seconds, exc
            )

    def close(self) -> None:
        self._client.close()


class RedisEventRelay:
    """The API's side: one subscription, for as long as the process serves."""

    def __init__(self, bus: EventBus, url: str, channel: str, retry_seconds: float = RETRY_SECONDS):
        self._bus = bus
        self._channel = channel
        self._retry_seconds = retry_seconds
        self._client = redis.asyncio.Redis.from_url(
            url,
            socket_connect_timeout=TIMEOUT_SECONDS,
            socket_keepalive=True,
            health_check_interval=PROBE_SECONDS,
        )
        #: Set while the subscription is live.
        self.listening = asyncio.Event()

    async def run(self) -> None:
        """Listen until cancelled. An outage is logged once, however long it lasts."""
        was_live = False
        quiet = False
        try:
            while True:
                try:
                    await self._listen(announce_gap=was_live)
                except (RedisError, OSError) as exc:
                    if self.listening.is_set():
                        was_live, quiet = True, False
                        self.listening.clear()
                    if not quiet:
                        log.warning(
                            "no progress events from the worker until Redis answers: %s", exc
                        )
                        quiet = True
                await asyncio.sleep(self._retry_seconds)
        finally:
            self.listening.clear()
            await self._client.aclose()

    async def _listen(self, announce_gap: bool) -> None:
        async with self._client.pubsub() as subscription:
            await subscription.subscribe(self._channel)
            while True:
                message = await subscription.get_message(timeout=PROBE_SECONDS)
                if message is None:
                    continue
                if message["type"] == "subscribe":
                    self.listening.set()
                    log.info("listening for progress events on %s", self._channel)
                    if announce_gap:
                        self._bus.announce(
                            "stream.gap",
                            {"detail": "events were lost; fetch the model version again"},
                        )
                elif message["type"] == "message":
                    self._relay(message["data"])

    def _relay(self, raw: bytes) -> None:
        try:
            envelope = json.loads(raw)
            topic, payload = envelope["topic"], envelope["payload"]
            frame = {"event": payload["event"], "data": dict(payload["data"]), "ts": payload["ts"]}
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("ignored a message on %s that is not an event: %r", self._channel, exc)
            return
        self._bus.deliver(topic, frame)
