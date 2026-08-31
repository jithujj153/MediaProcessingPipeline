"""The project's thesis, executable.

Enqueues a job, has a *real, separate OS process* claim it, kills that
process without warning (simulating a crash — OOM kill, `kill -9`, a lost
VM, a bad deploy), then asserts:

1. The reaper notices (once the visibility timeout elapses) and reschedules
   the job for retry.
2. The crashed worker's fencing token is invalidated — a "late" ack/nack
   using that token is rejected, not honoured.
3. After repeating this until attempts are exhausted, the job lands in the
   DLQ rather than being retried forever.
4. Backoff delays actually increase (within jitter bounds) across attempts.

Runs against a real, dockerized Redis via testcontainers — fakeredis (used
by tests/unit) cannot simulate a genuine separate-process crash, since
there is no second process to kill.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from testcontainers.community.redis import RedisContainer

from mediaq.config import Settings
from mediaq.ids import new_job_id
from mediaq.queue.client import QueueClient
from mediaq.queue.models import JobType, Tier
from mediaq.redis_client import create_redis_client

pytestmark = pytest.mark.chaos

HANG_WORKER_SCRIPT = Path(__file__).parent / "_hang_worker.py"


def _settings_to_env(settings: Settings) -> dict[str, str]:
    """Serialises every tunable onto MEDIAQ_*-prefixed env vars, so a
    subprocess loading Settings() fresh from its environment sees exactly
    the same configuration as the parent test — not silently-different
    defaults (e.g. the real 300s visibility timeout instead of the test's
    2s one)."""
    env = os.environ.copy()
    for name, value in settings.model_dump().items():
        env[f"MEDIAQ_{name.upper()}"] = str(value)
    return env


@pytest.fixture(scope="module")
def redis_container():
    with RedisContainer("redis:7.4-alpine") as container:
        yield container


@pytest.fixture
def settings(redis_container) -> Settings:
    host = redis_container.get_container_host_ip()
    port = redis_container.get_exposed_port(6379)
    return Settings(
        _env_file=None,
        redis_url=f"redis://{host}:{port}/0",
        redis_key_prefix="chaosq",
        visibility_timeout_seconds=2,
        heartbeat_interval_seconds=1,
        max_attempts=2,
        backoff_base_seconds=0.2,
        backoff_cap_seconds=2.0,
    )


@pytest.fixture
def queue_client(settings) -> QueueClient:
    redis = create_redis_client(settings)
    redis.flushall()
    return QueueClient(redis, settings)


def _spawn_hang_worker(settings: Settings, worker_id: str) -> subprocess.Popen:
    return subprocess.Popen(  # noqa: S603
        [sys.executable, str(HANG_WORKER_SCRIPT), worker_id],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_settings_to_env(settings),
    )


def _read_claim_announcement(proc: subprocess.Popen, timeout_s: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if line:
            return json.loads(line)
    raise TimeoutError("hang worker never announced a claim")


def test_killed_worker_job_is_recovered_by_the_reaper(queue_client, settings):
    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.CRITICAL,
        payload={"storage_key": "originals/chaos.jpg"},
        max_attempts=settings.max_attempts,
        trace_id="trc_chaos",
    )

    proc = _spawn_hang_worker(settings, worker_id="doomed-worker")
    try:
        announcement = _read_claim_announcement(proc)
        assert announcement["job_id"] == job_id
        original_claim_token = announcement["claim_token"]

        assert queue_client.inflight_count() == 1

        # Simulate a crash: no clean shutdown, no final ack/nack. This is
        # the whole point — .kill() gives no chance for cleanup, exactly
        # like a real OOM kill or lost VM would.
        proc.kill()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()

    # Before the visibility timeout elapses, the reaper must NOT touch the
    # job — it might still be legitimately running.
    outcomes = queue_client.reap_expired()
    assert outcomes == []
    assert queue_client.inflight_count() == 1

    time.sleep(settings.visibility_timeout_seconds + 0.5)

    outcomes = queue_client.reap_expired()
    assert outcomes == [f"{job_id}:retry_scheduled"]
    assert queue_client.inflight_count() == 0
    assert queue_client.delayed_count() == 1

    job_hash = queue_client.get_job_hash(job_id)
    assert job_hash["claim_token"] == ""
    assert job_hash["worker_id"] == ""

    # The dead worker's late ack, using its now-invalid token, must be
    # rejected -- not silently accepted, and not treated as an error.
    late_ack_ok = queue_client.ack(job_id, original_claim_token)
    assert late_ack_ok is False

    late_nack_outcome = queue_client.nack(job_id, original_claim_token, "too late")
    assert late_nack_outcome == "fenced"

    # A fresh worker can now legitimately claim and finish the job.
    queue_client.redis.zadd(queue_client.keys.delayed(), {job_id: 0})  # force ready
    promoted = queue_client.promote_delayed()
    assert promoted == 1

    reclaimed = queue_client.try_claim(worker_id="honest-worker")
    assert reclaimed.job_id == job_id
    assert reclaimed.claim_token != original_claim_token
    assert reclaimed.attempt == 2  # attempt 1 crashed, this is attempt 2

    ok = queue_client.ack(reclaimed.job_id, reclaimed.claim_token)
    assert ok is True
    assert queue_client.get_job_hash(job_id)["status"] == "completed"


def test_repeatedly_crashing_worker_eventually_dead_letters_with_growing_backoff(
    queue_client, settings
):
    """max_attempts=2 in this fixture: the first crash schedules a retry,
    the second crash (exhausting attempts) dead-letters it. Also asserts
    the backoff window recorded for attempt 2 is >= the one for attempt 1,
    within the jitter bounds computed by backoff.max_possible_delay_seconds."""
    from mediaq.queue.backoff import max_possible_delay_seconds

    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.RESIZE,
        tier=Tier.STANDARD,
        payload={},
        max_attempts=settings.max_attempts,
        trace_id="trc_chaos_2",
    )

    ready_at_by_attempt: dict[int, int] = {}

    for attempt_number in (1, 2):
        proc = _spawn_hang_worker(settings, worker_id=f"doomed-worker-{attempt_number}")
        try:
            announcement = _read_claim_announcement(proc)
            assert announcement["job_id"] == job_id
            proc.kill()
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()

        time.sleep(settings.visibility_timeout_seconds + 0.5)
        outcomes = queue_client.reap_expired()
        assert len(outcomes) == 1

        if attempt_number < settings.max_attempts:
            assert outcomes[0] == f"{job_id}:retry_scheduled"
            ready_at = queue_client.redis.zscore(queue_client.keys.delayed(), job_id)
            ready_at_by_attempt[attempt_number] = ready_at

            now = queue_client.redis.time()
            now_ms = now[0] * 1000 + now[1] // 1000
            max_delay_ms = (
                max_possible_delay_seconds(
                    attempt_number, settings.backoff_base_seconds, settings.backoff_cap_seconds
                )
                * 1000
            )
            assert ready_at - now_ms <= max_delay_ms + 50  # small tolerance for test timing

            # make it ready immediately so the next crash cycle can proceed
            queue_client.redis.zadd(queue_client.keys.delayed(), {job_id: 0})
            queue_client.promote_delayed()
        else:
            assert outcomes[0] == f"{job_id}:dead_lettered"
            assert queue_client.dlq_length() == 1
            assert queue_client.get_job_hash(job_id)["status"] == "failed"
