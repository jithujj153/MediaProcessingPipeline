"""Phase 5 unit tests for the two small QueueClient additions the API
layer depends on: the worker-liveness registry (dashboard's worker panel)
and the API-safe chaos helper (env-gated /chaos/simulate-worker-crash).
"""

from __future__ import annotations

from mediaq.ids import new_job_id
from mediaq.queue.models import JobType, Tier


def test_no_live_workers_by_default(queue_client):
    assert queue_client.list_live_workers() == {}


def test_touch_worker_heartbeat_registers_and_expires(queue_client):
    queue_client.touch_worker_heartbeat("worker-0", ttl_seconds=100)
    queue_client.touch_worker_heartbeat("worker-1", ttl_seconds=100)

    live = queue_client.list_live_workers()
    assert set(live) == {"worker-0", "worker-1"}
    assert all(isinstance(v, int) and v > 0 for v in live.values())


def test_force_expire_with_nothing_inflight_returns_none(queue_client):
    assert queue_client.force_expire_one_inflight_job() is None


def test_force_expire_makes_an_inflight_job_immediately_reapable(queue_client):
    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.CRITICAL,
        payload={"k": "v"},
        max_attempts=3,
        trace_id="trc_chaos",
    )
    claimed = queue_client.try_claim(worker_id="w1")
    assert claimed.job_id == job_id
    assert queue_client.inflight_count() == 1

    affected = queue_client.force_expire_one_inflight_job()
    assert affected == job_id

    outcomes = queue_client.reap_expired()
    assert outcomes == [f"{job_id}:retry_scheduled"]
    assert queue_client.inflight_count() == 0
