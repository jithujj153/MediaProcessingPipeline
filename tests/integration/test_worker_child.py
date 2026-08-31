"""Phase 4 integration test: the full claim -> download -> process ->
upload -> ack -> DB-sync pipeline, against real Redis + Postgres + MinIO
(the project's own docker-compose stack, not testcontainers — this test
specifically exercises the same infrastructure the demo runs against).
"""

from __future__ import annotations

import io

import pytest
from PIL import Image
from sqlalchemy import text

from mediaq.config import Settings
from mediaq.db.engine import get_engine, get_session_factory
from mediaq.db.repository import JobRepository, MediaFileRepository, UserRepository
from mediaq.ids import new_job_id
from mediaq.queue.client import QueueClient
from mediaq.queue.models import JobType, Tier
from mediaq.redis_client import create_redis_client
from mediaq.storage.keys import original_key
from mediaq.storage.object_store import ObjectStore
from mediaq.worker.child import WorkerChild

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    return Settings(redis_key_prefix="workerq", s3_bucket="mediaq")


@pytest.fixture
def queue_client(settings) -> QueueClient:
    redis = create_redis_client(settings)
    redis.flushall()
    return QueueClient(redis, settings)


@pytest.fixture
def db_session(settings):
    engine = get_engine(settings)
    with engine.connect() as conn:
        conn.execute(text("DELETE FROM media_files"))
        conn.execute(text("DELETE FROM jobs"))
        conn.execute(text("DELETE FROM users"))
        conn.commit()
    session_factory = get_session_factory(settings)
    with session_factory() as session:
        yield session


@pytest.fixture
def object_store(settings) -> ObjectStore:
    store = ObjectStore(settings)
    store.ensure_bucket()
    return store


def _make_jpeg(width=1200, height=800) -> bytes:
    image = Image.new("RGB", (width, height), (120, 40, 200))
    buf = io.BytesIO()
    image.save(buf, format="JPEG")
    return buf.getvalue()


def test_worker_processes_a_thumbnail_job_end_to_end(
    queue_client, db_session, object_store, settings
):
    users = UserRepository(db_session)
    jobs = JobRepository(db_session)
    user = users.get_or_create("worker_test_user", tier="premium")
    db_session.commit()

    job_id = new_job_id()
    storage_key = original_key(job_id, "photo.jpg")
    object_store.upload_bytes(storage_key, _make_jpeg(), "image/jpeg")

    payload = {"storage_key": storage_key}
    jobs.create_pending(
        job_id, user.id, "critical", JobType.THUMBNAIL.value, payload, 5, "trc_worker"
    )
    db_session.commit()

    queue_client.enqueue(job_id, JobType.THUMBNAIL, Tier.CRITICAL, payload, 5, "trc_worker")
    jobs.mark_queued(job_id)
    db_session.commit()

    worker = WorkerChild("test-worker-1", settings)
    claimed = worker.queue_client.claim("test-worker-1", block_seconds=2)
    assert claimed is not None
    assert claimed.job_id == job_id
    worker._process_one(claimed)  # noqa: SLF001 - direct call, no loop/signals needed for this test

    # Redis: job completed, no longer in flight
    job_hash = queue_client.get_job_hash(job_id)
    assert job_hash["status"] == "completed"
    assert queue_client.inflight_count() == 0

    # Postgres: row synced, media file recorded
    row = jobs.get(job_id)
    assert row.status == "completed"

    media = MediaFileRepository(db_session)
    files = media.list_for_job(job_id)
    assert len(files) == 1
    assert files[0].variant == "thumbnail"

    # MinIO: the derivative actually exists and is a valid, smaller JPEG
    assert object_store.object_exists(files[0].storage_key)
    derivative_bytes = object_store.download_bytes(files[0].storage_key)
    derivative_image = Image.open(io.BytesIO(derivative_bytes))
    assert derivative_image.width <= 256
    assert derivative_image.height <= 256


def test_worker_retries_a_job_with_missing_storage_key(queue_client, db_session, settings):
    users = UserRepository(db_session)
    jobs = JobRepository(db_session)
    user = users.get_or_create("worker_test_user_2", tier="free")
    db_session.commit()

    job_id = new_job_id()
    payload = {}  # no storage_key -> ProcessingError -> retryable nack
    jobs.create_pending(
        job_id, user.id, "bulk", JobType.THUMBNAIL.value, payload, 5, "trc_worker_2"
    )
    db_session.commit()
    queue_client.enqueue(job_id, JobType.THUMBNAIL, Tier.BULK, payload, 5, "trc_worker_2")
    jobs.mark_queued(job_id)
    db_session.commit()

    worker = WorkerChild("test-worker-2", settings)
    claimed = worker.queue_client.claim("test-worker-2", block_seconds=2)
    worker._process_one(claimed)  # noqa: SLF001

    job_hash = queue_client.get_job_hash(job_id)
    assert job_hash["status"] == "retry_scheduled"
    row = jobs.get(job_id)
    assert row.status == "retry_scheduled"
    assert row.last_error
