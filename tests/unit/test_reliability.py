"""Phase 2 unit tests: ack/nack fencing, heartbeat, delayed promotion, the
reaper's decision logic, and DLQ replay. All against fakeredis's embedded
Lua interpreter — real script execution, no live Redis needed.
"""

from __future__ import annotations

import time

from mediaq.ids import new_job_id
from mediaq.queue.dlq import DlqInspector
from mediaq.queue.models import JobType, Tier


def _enqueue_and_claim(queue_client, tier=Tier.CRITICAL, worker_id="w1"):
    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=tier,
        payload={"k": "v"},
        max_attempts=3,
        trace_id="trc_1",
    )
    claimed = queue_client.try_claim(worker_id=worker_id)
    assert claimed.job_id == job_id
    return claimed


def test_ack_marks_completed_and_clears_inflight(queue_client):
    claimed = _enqueue_and_claim(queue_client)
    ok = queue_client.ack(claimed.job_id, claimed.claim_token)
    assert ok is True

    job_hash = queue_client.get_job_hash(claimed.job_id)
    assert job_hash["status"] == "completed"
    assert queue_client.inflight_count() == 0


def test_ack_with_stale_token_is_fenced(queue_client):
    claimed = _enqueue_and_claim(queue_client)
    ok = queue_client.ack(claimed.job_id, claim_token="not-the-real-token")
    assert ok is False

    job_hash = queue_client.get_job_hash(claimed.job_id)
    assert job_hash["status"] == "processing"  # unaffected by the fenced ack


def test_nack_schedules_retry_when_attempts_remain(queue_client):
    claimed = _enqueue_and_claim(queue_client)  # max_attempts=3, attempt=1
    outcome = queue_client.nack(claimed.job_id, claimed.claim_token, "boom")
    assert outcome == "retry_scheduled"

    job_hash = queue_client.get_job_hash(claimed.job_id)
    assert job_hash["status"] == "retry_scheduled"
    assert job_hash["last_error"] == "boom"
    assert queue_client.inflight_count() == 0
    assert queue_client.delayed_count() == 1


def test_nack_dead_letters_after_max_attempts(queue_client):
    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.BULK,
        payload={},
        max_attempts=1,
        trace_id="trc_1",
    )
    claimed = queue_client.try_claim(worker_id="w1")  # attempt becomes 1 == max_attempts
    outcome = queue_client.nack(claimed.job_id, claimed.claim_token, "still broken")
    assert outcome == "dead_lettered"

    job_hash = queue_client.get_job_hash(job_id)
    assert job_hash["status"] == "failed"
    assert queue_client.dlq_length() == 1
    assert queue_client.delayed_count() == 0


def test_nack_with_stale_token_is_fenced_and_does_not_touch_state(queue_client):
    claimed = _enqueue_and_claim(queue_client)
    outcome = queue_client.nack(claimed.job_id, "wrong-token", "boom")
    assert outcome == "fenced"
    job_hash = queue_client.get_job_hash(claimed.job_id)
    assert job_hash["status"] == "processing"


def test_heartbeat_extends_deadline_and_rejects_stale_token(queue_client, fake_redis):
    claimed = _enqueue_and_claim(queue_client)
    before = fake_redis.zscore(queue_client.keys.inflight_deadlines(), claimed.job_id)

    time.sleep(0.01)
    ok = queue_client.heartbeat(claimed.job_id, claimed.claim_token)
    assert ok is True
    after = fake_redis.zscore(queue_client.keys.inflight_deadlines(), claimed.job_id)
    assert after >= before

    stale_ok = queue_client.heartbeat(claimed.job_id, "wrong-token")
    assert stale_ok is False


def test_heartbeat_on_already_reaped_job_is_a_harmless_noop(queue_client, fake_redis):
    """A job that was reaped is removed from the inflight zset and given a
    fresh (empty) claim_token. A zombie worker's heartbeat for it must not
    resurrect the entry or throw."""
    claimed = _enqueue_and_claim(queue_client)
    fake_redis.zrem(queue_client.keys.inflight_deadlines(), claimed.job_id)  # simulate reap
    fake_redis.hset(queue_client.keys.job(claimed.job_id), "claim_token", "")

    ok = queue_client.heartbeat(claimed.job_id, claimed.claim_token)
    assert ok is False
    assert queue_client.inflight_count() == 0


def test_promote_delayed_moves_ready_jobs_back_to_their_tier(queue_client, fake_redis):
    claimed = _enqueue_and_claim(queue_client, tier=Tier.STANDARD)
    queue_client.nack(claimed.job_id, claimed.claim_token, "transient failure")
    assert queue_client.delayed_count() == 1

    # force the ready_at into the past so promotion picks it up regardless of jitter
    fake_redis.zadd(queue_client.keys.delayed(), {claimed.job_id: 0})

    promoted = queue_client.promote_delayed()
    assert promoted == 1
    assert queue_client.delayed_count() == 0
    assert queue_client.queue_depth("standard") == 1

    job_hash = queue_client.get_job_hash(claimed.job_id)
    assert job_hash["status"] == "queued"


def test_reap_requeues_expired_inflight_job_and_invalidates_its_token(
    queue_client, fake_redis, settings
):
    claimed = _enqueue_and_claim(queue_client)  # settings.visibility_timeout_seconds == 1
    time.sleep(1.2)

    outcomes = queue_client.reap_expired()
    assert outcomes == [f"{claimed.job_id}:retry_scheduled"]

    job_hash = queue_client.get_job_hash(claimed.job_id)
    assert job_hash["claim_token"] == ""  # fencing token invalidated
    assert job_hash["worker_id"] == ""
    assert queue_client.inflight_count() == 0
    assert queue_client.delayed_count() == 1

    # the zombie worker's late ack must now be rejected
    late_ack_ok = queue_client.ack(claimed.job_id, claimed.claim_token)
    assert late_ack_ok is False


def test_reap_dead_letters_when_attempts_exhausted(queue_client, fake_redis):
    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.CRITICAL,
        payload={},
        max_attempts=1,
        trace_id="trc_1",
    )
    queue_client.try_claim(worker_id="w1")  # attempt=1 == max_attempts=1
    time.sleep(1.2)

    outcomes = queue_client.reap_expired()
    assert outcomes == [f"{job_id}:dead_lettered"]
    assert queue_client.dlq_length() == 1


def test_reap_never_touches_jobs_still_within_their_deadline(queue_client, settings):
    _enqueue_and_claim(queue_client)
    outcomes = queue_client.reap_expired()  # called immediately, well before the 1s timeout
    assert outcomes == []
    assert queue_client.inflight_count() == 1


def test_dlq_inspector_lists_and_replays(queue_client):
    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.BULK,
        payload={"x": 1},
        max_attempts=1,
        trace_id="trc_1",
    )
    claimed = queue_client.try_claim(worker_id="w1")
    queue_client.nack(claimed.job_id, claimed.claim_token, "permanent failure")

    dlq = DlqInspector(queue_client)
    assert dlq.length() == 1
    entries = dlq.list_entries()
    assert len(entries) == 1
    assert entries[0].job_id == job_id
    assert entries[0].status == "failed"

    outcome = dlq.replay(job_id)
    assert outcome == "replayed"
    assert dlq.length() == 0
    assert queue_client.queue_depth("bulk") == 1

    job_hash = queue_client.get_job_hash(job_id)
    assert job_hash["status"] == "queued"
    assert job_hash["attempt"] == "0"
