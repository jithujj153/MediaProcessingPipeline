"""Redis connection factory.

One place that decides connection-level behaviour — `decode_responses=True`
so every layer above this works with `str`, never `bytes`. Getting this
wrong (or inconsistent across modules) is a classic source of `TypeError:
a bytes-like object is required, not 'str'` bugs that only show up once
real data flows through, not in a quick REPL check.
"""

from __future__ import annotations

from redis import Redis

from mediaq.config import Settings


def create_redis_client(settings: Settings) -> Redis:
    return Redis.from_url(settings.redis_url, decode_responses=True)
