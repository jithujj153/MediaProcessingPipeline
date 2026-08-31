"""The reconciler: closes the gap in the outbox-lite enqueue pattern.

The API's enqueue flow is: (1) insert a Postgres row with status
`pending_enqueue` and commit, (2) push the job into Redis, (3) flip the row
to `queued`. If the process dies between (1) and (3) — the exact "dual
write with no transaction" gap the original plan didn't account for — the
row is stuck forever in `pending_enqueue` with nothing ever having pushed
it into Redis (or having pushed it, but not recorded that fact).

This loop periodically finds rows stuck in `pending_enqueue` past a grace
period (long enough that a merely-slow-but-healthy request isn't falsely
"fixed" mid-flight) and finishes the job: call enqueue() again — safe,
because enqueue.lua is idempotent on job_id — then sync the Postgres row to
whatever Redis now says the job's real status is (which may already be
past "queued" if some time has passed).
"""

from __future__ import annotations

import json
import threading

from sqlalchemy.orm import Session, sessionmaker

from mediaq.config import Settings, get_settings
from mediaq.db.engine import get_session_factory
from mediaq.db.repository import JobRepository
from mediaq.logging import configure_logging, get_logger
from mediaq.queue.client import QueueClient
from mediaq.queue.models import JobType, Tier
from mediaq.redis_client import create_redis_client
from mediaq.services.base import ServiceLoop

logger = get_logger(__name__)

POLL_INTERVAL_SECONDS = 5.0
STUCK_THRESHOLD_SECONDS = 30


def reconcile_once(
    session: Session,
    queue_client: QueueClient,
    stuck_threshold_seconds: int = STUCK_THRESHOLD_SECONDS,
) -> list[str]:
    """The actual unit of work, factored out from the ServiceLoop so it can
    be called directly and synchronously from tests/integration without
    needing to spin up (and tear down) a background thread."""
    repo = JobRepository(session)
    stuck_jobs = repo.list_stuck_pending_enqueue(stuck_threshold_seconds)
    resolved_job_ids: list[str] = []

    for job in stuck_jobs:
        queue_client.enqueue(
            job_id=job.id,
            job_type=JobType(job.job_type),
            tier=Tier(job.tier),
            payload=json.loads(job.payload_json),
            max_attempts=job.max_attempts,
            trace_id=job.trace_id,
        )
        job_hash = queue_client.get_job_hash(job.id)
        redis_status = job_hash.get("status", "queued")
        repo.sync_status_from_redis(job.id, redis_status)
        logger.warning(
            "reconciled_stuck_job",
            job_id=job.id,
            age_seconds=stuck_threshold_seconds,
            resolved_status=redis_status,
        )
        resolved_job_ids.append(job.id)

    if resolved_job_ids:
        session.commit()

    return resolved_job_ids


def run(settings: Settings | None = None, stop_event: threading.Event | None = None) -> None:
    settings = settings or get_settings()
    redis = create_redis_client(settings)
    queue_client = QueueClient(redis, settings)
    session_factory: sessionmaker[Session] = get_session_factory(settings)

    def tick() -> None:
        with session_factory() as session:
            reconcile_once(session, queue_client)

    ServiceLoop("reconciler", POLL_INTERVAL_SECONDS, tick, stop_event=stop_event).run_forever()


if __name__ == "__main__":
    configure_logging()
    run()
