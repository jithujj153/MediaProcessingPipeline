"""The reaper: crash recovery, made concrete.

Scans the in-flight sorted set for jobs whose visibility deadline has
passed. A healthy worker heartbeats its job's deadline forward every
`heartbeat_interval_seconds`; if a deadline is still expired by the time
the reaper looks, the simplest explanation is that the worker holding it is
dead (crashed, OOM-killed, `kill -9`'d, the box lost power — the reaper
doesn't need to know which). It requeues the job (with backoff) or
dead-letters it if attempts are exhausted, and invalidates the job's
fencing token so the actually-dead worker can never affect it again.

This loop, and the `SIGKILL`-a-worker test that exercises it
(tests/chaos/test_crash_recovery.py), is the single artifact in this
project that proves the difference between "a queue that loses jobs when a
worker dies" and "a queue that doesn't."
"""

from __future__ import annotations

import threading

from mediaq import metrics
from mediaq.config import Settings, get_settings
from mediaq.logging import configure_logging, get_logger
from mediaq.queue.client import QueueClient
from mediaq.redis_client import create_redis_client
from mediaq.services.base import ServiceLoop

logger = get_logger(__name__)

# Deliberately more frequent than the visibility timeout itself — a job
# should be noticed within roughly one poll interval of its deadline
# passing, not up to a full extra timeout window later.
POLL_INTERVAL_SECONDS = 2.0


def run(settings: Settings | None = None, stop_event: threading.Event | None = None) -> None:
    settings = settings or get_settings()
    redis = create_redis_client(settings)
    queue_client = QueueClient(redis, settings)

    def tick() -> None:
        outcomes = queue_client.reap_expired()
        if outcomes:
            retried = sum(1 for o in outcomes if o.endswith(":retry_scheduled"))
            dead_lettered = sum(1 for o in outcomes if o.endswith(":dead_lettered"))
            if retried:
                metrics.REAPER_RECOVERIES.labels(outcome="retry_scheduled").inc(retried)
            if dead_lettered:
                metrics.REAPER_RECOVERIES.labels(outcome="dead_lettered").inc(dead_lettered)
            logger.warning(
                "jobs_reaped",
                total=len(outcomes),
                retry_scheduled=retried,
                dead_lettered=dead_lettered,
                job_ids=[o.rsplit(":", 1)[0] for o in outcomes],
            )

    ServiceLoop("reaper", POLL_INTERVAL_SECONDS, tick, stop_event=stop_event).run_forever()


if __name__ == "__main__":
    configure_logging()
    run()
