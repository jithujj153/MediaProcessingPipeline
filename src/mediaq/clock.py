"""A single source of truth for "now".

Every deadline, backoff, and heartbeat in this system is computed from
Redis's own TIME command rather than each process's local clock. If workers,
the reaper, and the delayed poller each trusted their own clock, ordinary
clock skew between machines/containers would silently corrupt visibility
timeouts (a job could be reaped while still legitimately in flight, or never
reaped despite the worker being long dead). Centralising on Redis's clock
costs one round trip but removes an entire class of flaky bugs.
"""

from __future__ import annotations

from redis import Redis
from redis.asyncio import Redis as AsyncRedis


def now_ms(client: Redis) -> int:
    """Current server time in epoch milliseconds, from Redis TIME."""
    seconds, microseconds = client.time()
    return int(seconds) * 1000 + int(microseconds) // 1000


async def now_ms_async(client: AsyncRedis) -> int:
    seconds, microseconds = await client.time()
    return int(seconds) * 1000 + int(microseconds) // 1000
