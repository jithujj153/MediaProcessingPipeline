"""Phase 3 integration tests: the outbox-lite lifecycle (pending_enqueue ->
queued -> synced-from-redis) and the conditional-UPDATE guard against
overwriting terminal states, against a real Postgres via testcontainers.

Uses a real database (not sqlite) because the conditional UPDATE pattern
(`WHERE status NOT IN (...)`) and datetime handling should be verified
against the actual engine this project runs on in production/demo.
"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from testcontainers.community.postgres import PostgresContainer

from mediaq.db.models import Base
from mediaq.db.repository import JobRepository, MediaFileRepository, UserRepository
from mediaq.ids import new_job_id
from mediaq.storage.keys import derived_key, original_key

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


def test_outbox_lite_lifecycle(session):
    users = UserRepository(session)
    jobs = JobRepository(session)

    user = users.get_or_create("user_1", tier="premium")
    session.commit()

    job_id = new_job_id()
    jobs.create_pending(
        job_id=job_id,
        user_id=user.id,
        tier="critical",
        job_type="thumbnail",
        payload={"storage_key": original_key(job_id, "a.jpg")},
        max_attempts=5,
        trace_id="trc_1",
    )
    session.commit()

    fetched = jobs.get(job_id)
    assert fetched.status == "pending_enqueue"
    assert "storage_key" in fetched.payload_json

    assert jobs.mark_queued(job_id) is True
    session.commit()
    assert jobs.get(job_id).status == "queued"

    # calling mark_queued again is a no-op (row already moved past pending_enqueue)
    assert jobs.mark_queued(job_id) is False


def test_sync_status_never_overwrites_a_terminal_state(session):
    users = UserRepository(session)
    jobs = JobRepository(session)
    user = users.get_or_create("user_2")
    session.commit()

    job_id = new_job_id()
    jobs.create_pending(
        job_id=job_id,
        user_id=user.id,
        tier="bulk",
        job_type="resize",
        payload={},
        max_attempts=3,
        trace_id="trc_2",
    )
    session.commit()

    assert jobs.sync_status_from_redis(job_id, "completed", attempt=1) is True
    session.commit()
    assert jobs.get(job_id).status == "completed"

    # a stray/late update trying to move a completed job back must be rejected
    assert jobs.sync_status_from_redis(job_id, "processing", attempt=2) is False
    session.commit()
    assert jobs.get(job_id).status == "completed"

    # but an explicit replay is allowed to override it
    assert jobs.mark_replayed(job_id) is True
    session.commit()
    reloaded = jobs.get(job_id)
    assert reloaded.status == "queued"
    assert reloaded.attempt_count == 0


def test_list_stuck_pending_enqueue_only_returns_old_enough_rows(session):
    users = UserRepository(session)
    jobs = JobRepository(session)
    user = users.get_or_create("user_3")
    session.commit()

    fresh_job_id = new_job_id()
    stuck_job_id = new_job_id()
    jobs.create_pending(fresh_job_id, user.id, "standard", "thumbnail", {}, 5, "trc_fresh")
    jobs.create_pending(stuck_job_id, user.id, "standard", "thumbnail", {}, 5, "trc_stuck")
    session.commit()

    # backdate the "stuck" row's created_at well past the threshold
    session.execute(
        text("UPDATE jobs SET created_at = :ts WHERE id = :id"),
        {
            "ts": dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(seconds=120),
            "id": stuck_job_id,
        },
    )
    session.commit()

    stuck = jobs.list_stuck_pending_enqueue(older_than_seconds=30)
    stuck_ids = {j.id for j in stuck}
    assert stuck_job_id in stuck_ids
    assert fresh_job_id not in stuck_ids


def test_media_file_repository_tracks_variants(session):
    users = UserRepository(session)
    jobs = JobRepository(session)
    media = MediaFileRepository(session)

    user = users.get_or_create("user_4")
    session.commit()
    job_id = new_job_id()
    jobs.create_pending(job_id, user.id, "critical", "thumbnail", {}, 5, "trc_4")
    session.commit()

    media.add(
        new_job_id(),
        job_id,
        original_key(job_id, "a.jpg"),
        "image/jpeg",
        "original",
        size_bytes=5000,
    )
    media.add(
        new_job_id(),
        job_id,
        derived_key(job_id, "thumbnail", "jpg"),
        "image/jpeg",
        "thumbnail",
        width=256,
        height=256,
        size_bytes=800,
    )
    session.commit()

    files = media.list_for_job(job_id)
    variants = {f.variant for f in files}
    assert variants == {"original", "thumbnail"}
