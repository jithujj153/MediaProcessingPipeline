"""Phase 3 integration test: the reconciler actually closes the
outbox-lite gap — a job whose Postgres row exists but which never made it
into Redis (simulating a crash between the two writes) gets pushed into
Redis and its row synced, the next time the reconciler runs.
"""

from __future__ import annotations

import datetime as dt

import fakeredis
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from testcontainers.community.postgres import PostgresContainer

from mediaq.config import Settings
from mediaq.db.models import Base
from mediaq.db.repository import JobRepository, UserRepository
from mediaq.ids import new_job_id
from mediaq.queue.client import QueueClient
from mediaq.services.reconciler import reconcile_once

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def postgres_container():
    with PostgresContainer("postgres:16-alpine") as container:
        yield container


@pytest.fixture
def session(postgres_container) -> Session:
    engine = create_engine(postgres_container.get_connection_url(driver="psycopg"))
    Base.metadata.create_all(engine)
    session_factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    with session_factory() as s:
        yield s
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def queue_client() -> QueueClient:
    settings = Settings(_env_file=None, redis_key_prefix="reconq")
    redis = fakeredis.FakeStrictRedis(decode_responses=True)
    return QueueClient(redis, settings)


def test_reconciler_pushes_never_enqueued_job_into_redis_and_syncs_row(session, queue_client):
    users = UserRepository(session)
    jobs = JobRepository(session)
    user = users.get_or_create("recon_user")
    session.commit()

    job_id = new_job_id()
    # Simulates the API's step 1 (Postgres commit) having happened, but
    # step 2 (Redis enqueue) never running — e.g. the process was killed
    # right in between the two.
    jobs.create_pending(
        job_id=job_id,
        user_id=user.id,
        tier="critical",
        job_type="thumbnail",
        payload={"storage_key": "originals/x/y.jpg"},
        max_attempts=5,
        trace_id="trc_recon",
    )
    session.commit()
    session.execute(
        text("UPDATE jobs SET created_at = :ts WHERE id = :id"),
        {
            "ts": dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(seconds=60),
            "id": job_id,
        },
    )
    session.commit()

    assert queue_client.get_job_hash(job_id) == {}  # confirms Redis never saw this job

    resolved = reconcile_once(session, queue_client, stuck_threshold_seconds=30)
    assert resolved == [job_id]

    job_hash = queue_client.get_job_hash(job_id)
    assert job_hash["status"] == "queued"
    assert queue_client.queue_depth("critical") == 1

    row = jobs.get(job_id)
    assert row.status == "queued"


def test_reconciler_ignores_jobs_still_within_the_grace_period(session, queue_client):
    users = UserRepository(session)
    jobs = JobRepository(session)
    user = users.get_or_create("recon_user_2")
    session.commit()

    job_id = new_job_id()
    jobs.create_pending(job_id, user.id, "bulk", "thumbnail", {}, 5, "trc_recon_2")
    session.commit()  # created_at is "now" — well within the grace period

    resolved = reconcile_once(session, queue_client, stuck_threshold_seconds=30)
    assert resolved == []
    assert queue_client.get_job_hash(job_id) == {}


def test_reconciler_syncs_row_to_a_status_past_queued_if_time_has_passed(session, queue_client):
    """If the job actually *did* make it into Redis and even got claimed
    before the reconciler runs (e.g. the original request's Redis call
    succeeded but the final Postgres 'mark_queued' write is what crashed),
    the reconciler must reflect that real state, not blindly stamp
    'queued' over it."""
    users = UserRepository(session)
    jobs = JobRepository(session)
    user = users.get_or_create("recon_user_3")
    session.commit()

    job_id = new_job_id()
    jobs.create_pending(
        job_id=job_id,
        user_id=user.id,
        tier="standard",
        job_type="resize",
        payload={"storage_key": "originals/x/z.jpg"},
        max_attempts=5,
        trace_id="trc_recon_3",
    )
    session.commit()
    session.execute(
        text("UPDATE jobs SET created_at = :ts WHERE id = :id"),
        {
            "ts": dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(seconds=60),
            "id": job_id,
        },
    )
    session.commit()

    # simulate: the original request's Redis write actually succeeded, and
    # a worker even claimed it, before the reconciler ever looks
    from mediaq.queue.models import JobType, Tier

    queue_client.enqueue(
        job_id,
        JobType.RESIZE,
        Tier.STANDARD,
        {"storage_key": "originals/x/z.jpg"},
        5,
        "trc_recon_3",
    )
    queue_client.try_claim(worker_id="w1")

    resolved = reconcile_once(session, queue_client, stuck_threshold_seconds=30)
    assert resolved == [job_id]

    row = jobs.get(job_id)
    assert row.status == "processing"  # reflects reality, not a blind "queued"
