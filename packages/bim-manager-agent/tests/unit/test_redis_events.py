"""Events between processes: from the worker's bus to a subscriber of the API's."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

import pytest
import redis

from app.api.events import EventBus
from app.api.redis_events import RedisEventPublisher, RedisEventRelay


@contextlib.asynccontextmanager
async def _relaying(bus: EventBus, url: str, channel: str, retry_seconds: float = 0.1):
    relay = RedisEventRelay(bus, url, channel, retry_seconds=retry_seconds)
    task = asyncio.create_task(relay.run())
    try:
        yield relay
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _next(sub) -> dict:
    return await asyncio.wait_for(sub.queue.get(), timeout=5)


async def _listening(relay: RedisEventRelay) -> None:
    await asyncio.wait_for(relay.listening.wait(), timeout=5)


async def test_what_the_worker_publishes_reaches_the_apis_subscribers(settings, live_redis):
    worker_bus, api_bus = EventBus(), EventBus()
    publisher = RedisEventPublisher(live_redis, settings.event_channel)
    worker_bus.forward_to(publisher.publish)
    mine, other = api_bus.subscribe("model-1"), api_bus.subscribe("model-2")

    async with _relaying(api_bus, live_redis, settings.event_channel) as relay:
        await _listening(relay)
        for n in (1, 2):
            await asyncio.to_thread(worker_bus.publish, "model-1", "zone.resolved", {"n": n})
        frames = [await _next(mine), await _next(mine)]
    publisher.close()

    assert [(f["event"], f["data"]) for f in frames] == [
        ("zone.resolved", {"n": 1}),
        ("zone.resolved", {"n": 2}),
    ]
    assert time.time() - frames[0]["ts"] < 60, "the time is when it happened"
    assert other.queue.empty()


async def test_two_installations_on_one_redis_do_not_hear_each_other(settings, live_redis):
    bus = EventBus()
    sub = bus.subscribe("*")
    ours = RedisEventPublisher(live_redis, settings.event_channel)
    theirs = RedisEventPublisher(live_redis, f"{settings.event_channel}-other")
    async with _relaying(bus, live_redis, settings.event_channel) as relay:
        await _listening(relay)
        for publisher, name in ((theirs, "theirs"), (ours, "ours")):
            await asyncio.to_thread(publisher.publish, "t", {"event": name, "data": {}, "ts": 0.0})
            publisher.close()
        assert (await _next(sub))["event"] == "ours"
    assert sub.queue.empty()


async def test_a_message_that_is_no_event_does_not_end_the_relay(settings, live_redis, caplog):
    bus = EventBus()
    sub = bus.subscribe("t")
    client = redis.Redis.from_url(live_redis)
    publisher = RedisEventPublisher(live_redis, settings.event_channel)
    async with _relaying(bus, live_redis, settings.event_channel) as relay:
        await _listening(relay)
        for junk in (b"\xff not json", b"[]", b'{"topic": "t"}', b'{"topic": "t", "payload": 3}'):
            await asyncio.to_thread(client.publish, settings.event_channel, junk)
        await asyncio.to_thread(publisher.publish, "t", {"event": "good", "data": {}, "ts": 1.0})
        assert await _next(sub) == {"event": "good", "data": {}, "ts": 1.0}
    client.close()
    publisher.close()
    assert sum("that is not an event" in r.message for r in caplog.records) == 4


async def test_the_relay_waits_for_redis_quietly_and_says_when_events_were_lost(
    settings, live_redis, redis_proxy, caplog
):
    caplog.set_level(logging.WARNING, logger="app.api.redis_events")
    bus = EventBus()
    sub = bus.subscribe("t")

    def warnings() -> int:
        return sum("no progress events" in r.message for r in caplog.records)

    async with redis_proxy(live_redis) as proxy:
        url = proxy.url
        await proxy.cut()
        publisher = RedisEventPublisher(url, settings.event_channel, retry_seconds=0.0)
        async with _relaying(bus, url, settings.event_channel, retry_seconds=0.05) as relay:
            await asyncio.sleep(0.5)
            assert not relay.listening.is_set()
            assert warnings() == 1, "many attempts, one line in the log"

            await proxy.open()
            await _listening(relay)
            assert sub.queue.empty(), "nothing had been heard, so nothing was missed"

            await proxy.interrupt(seconds=0.3)
            assert (await _next(sub))["event"] == "stream.gap"
            assert warnings() == 2

            await asyncio.to_thread(publisher.publish, "t", {"event": "x", "data": {}, "ts": 1.0})
            assert (await _next(sub))["event"] == "x"
        publisher.close()


def test_a_run_is_not_held_up_by_a_redis_that_is_gone(settings, no_redis, caplog):
    publisher = RedisEventPublisher(no_redis, settings.event_channel, retry_seconds=60.0)
    started = time.monotonic()
    for n in range(200):
        publisher.publish("t", {"event": "tick", "data": {"n": n}, "ts": 0.0})
    publisher.close()
    assert time.monotonic() - started < 2.0
    assert sum("events are being lost" in r.message for r in caplog.records) == 1


def test_the_api_starts_serves_and_stops_without_redis(no_redis, client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.app.state.event_relay.listening.is_set() is False


@pytest.mark.parametrize("prefix", ["one", "two"])
def test_the_queue_and_the_channel_are_named_after_the_installation(monkeypatch, prefix):
    from app.config import Settings

    monkeypatch.setenv("MEPJ_REDIS_PREFIX", prefix)
    assert (Settings().ingest_queue, Settings().event_channel) == (
        f"{prefix}:ingest",
        f"{prefix}:events",
    )
