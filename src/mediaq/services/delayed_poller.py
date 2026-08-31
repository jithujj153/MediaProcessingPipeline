"""The delayed-jobs poller.

Runs promote_delayed.lua on a ~1s loop, moving jobs whose backoff has
elapsed back onto their tier's queue. This is deliberately a poll rather
than push-based: the delayed set's whole purpose is "wait until a specific
timestamp", and there is no Redis primitive that notifies you when a sorted
set's minimum score crosses a threshold — polling a cheap ZRANGEBYSCORE
once a second is the standard, honest way to implement this, not a
shortcut.
"""

from __future__ import annotations

import threading

from mediaq.config import Settings, get_settings
from mediaq.logging import configure_logging, get_logger
from mediaq.queue.client import QueueClient
from mediaq.redis_client import create_redis_client
from mediaq.services.base import ServiceLoop

logger = get_logger(__name__)

POLL_INTERVAL_SECONDS = 1.0


def run(settings: Settings | None = None, stop_event: threading.Event | None = None) -> None:
    settings = settings or get_settings()
    redis = create_redis_client(settings)
    queue_client = QueueClient(redis, settings)

    def tick() -> None:
        promoted = queue_client.promote_delayed()
        if promoted:
            logger.info("delayed_jobs_promoted", count=promoted)

    ServiceLoop("delayed_poller", POLL_INTERVAL_SECONDS, tick, stop_event=stop_event).run_forever()


if __name__ == "__main__":
    configure_logging()
    run()
