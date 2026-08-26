"""Shared fixtures.

`fake_redis` gives unit tests a real Lua interpreter (fakeredis embeds one)
without needing a live Redis server, so the WRR/claim/ack/nack scripts get
exercised for real, not mocked away. Integration/chaos tests (Phase 2/3)
instead use testcontainers to run against an actual Redis + Postgres, since
fakeredis cannot simulate a real process crash.
"""

from __future__ import annotations

import fakeredis
import pytest

from mediaq.config import Settings
from mediaq.queue.client import QueueClient


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        redis_key_prefix="testq",
        queue_weights_critical=3,
        queue_weights_standard=2,
        queue_weights_bulk=1,
        visibility_timeout_seconds=1,  # short, so reaper/heartbeat tests run fast
        heartbeat_interval_seconds=1,
        max_attempts=3,
        backoff_base_seconds=0.1,
        backoff_cap_seconds=1.0,
    )


@pytest.fixture
def fake_redis():
    server = fakeredis.FakeServer()
    client = fakeredis.FakeStrictRedis(server=server, decode_responses=True, lib_name=None)
    yield client
    client.flushall()


@pytest.fixture
def queue_client(fake_redis, settings) -> QueueClient:
    return QueueClient(redis=fake_redis, settings=settings)
