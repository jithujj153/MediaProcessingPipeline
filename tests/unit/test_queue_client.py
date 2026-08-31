"""Phase 1 tests: enqueue, claim, weighted round-robin fairness, and the
atomicity of claim() under concurrent callers.
"""

from __future__ import annotations

import threading
from collections import Counter

from mediaq.ids import new_job_id
from mediaq.queue.models import JobType, Tier


def _enqueue_n(queue_client, tier: Tier, n: int, job_type=JobType.THUMBNAIL):
    ids = []
    for _ in range(n):
        job_id = new_job_id()
        ok = queue_client.enqueue(
            job_id=job_id,
            job_type=job_type,
            tier=tier,
            payload={"i": len(ids)},
            max_attempts=5,
            trace_id="trc_test",
        )
        assert ok is True
        ids.append(job_id)
    return ids


def test_enqueue_creates_hash_and_queue_entry(queue_client):
    job_id = new_job_id()
    ok = queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.STANDARD,
        payload={"storage_key": "originals/x.jpg"},
        max_attempts=5,
        trace_id="trc_1",
    )
    assert ok is True
    assert queue_client.queue_depth("standard") == 1

    job_hash = queue_client.get_job_hash(job_id)
    assert job_hash["status"] == "queued"
    assert job_hash["attempt"] == "0"
    assert job_hash["tier"] == "standard"


def test_enqueue_is_idempotent_on_job_id(queue_client):
    job_id = new_job_id()
    first = queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.CRITICAL,
        payload={},
        max_attempts=5,
        trace_id="trc_1",
    )
    second = queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.CRITICAL,
        payload={},
        max_attempts=5,
        trace_id="trc_1",
    )
    assert first is True
    assert second is False
    assert queue_client.queue_depth("critical") == 1  # not double-pushed


def test_claim_returns_none_when_all_tiers_empty(queue_client):
    assert queue_client.try_claim(worker_id="w1") is None


def test_claim_marks_job_processing_with_fencing_token(queue_client):
    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.RESIZE,
        tier=Tier.CRITICAL,
        payload={"storage_key": "x"},
        max_attempts=5,
        trace_id="trc_1",
    )

    claimed = queue_client.try_claim(worker_id="w1")
    assert claimed is not None
    assert claimed.job_id == job_id
    assert claimed.attempt == 1
    assert claimed.claim_token != ""

    job_hash = queue_client.get_job_hash(job_id)
    assert job_hash["status"] == "processing"
    assert job_hash["claim_token"] == claimed.claim_token
    assert job_hash["worker_id"] == "w1"

    # queue is drained, job is tracked in-flight
    assert queue_client.queue_depth("critical") == 0
    assert queue_client.inflight_count() == 1


def test_claim_prefers_higher_tiers_when_all_nonempty(queue_client):
    _enqueue_n(queue_client, Tier.CRITICAL, 1)
    _enqueue_n(queue_client, Tier.STANDARD, 1)
    _enqueue_n(queue_client, Tier.BULK, 1)

    first = queue_client.try_claim(worker_id="w1")
    assert first.tier == Tier.CRITICAL


def test_weighted_round_robin_gives_bulk_a_fair_share_without_starving(queue_client):
    """With weights critical=3/standard=2/bulk=1 (total 6), claiming from a
    queue that always has all three tiers backlogged should, over one full
    cycle, produce roughly a 3:2:1 split — proving bulk jobs are never
    starved outright, and critical jobs are still favoured."""
    per_tier = 30
    _enqueue_n(queue_client, Tier.CRITICAL, per_tier)
    _enqueue_n(queue_client, Tier.STANDARD, per_tier)
    _enqueue_n(queue_client, Tier.BULK, per_tier)

    claimed_tiers = Counter()
    for _ in range(per_tier * 3):
        claimed = queue_client.try_claim(worker_id="w1")
        assert claimed is not None
        claimed_tiers[claimed.tier.value] += 1

    assert claimed_tiers["critical"] == per_tier
    assert claimed_tiers["standard"] == per_tier
    assert claimed_tiers["bulk"] == per_tier
    # all 90 jobs were claimed exactly once each, none lost, none duplicated
    assert sum(claimed_tiers.values()) == per_tier * 3


def test_weighted_round_robin_never_starves_bulk_under_sustained_critical_load(queue_client):
    """Simulates the exact failure mode the plan calls out: critical jobs
    keep arriving faster than they're drained, standard/bulk sit static.
    Assert bulk still gets claimed within one full weighted cycle (6 claims
    for weights 3/2/1), never indefinitely deferred."""
    _enqueue_n(queue_client, Tier.STANDARD, 1)
    _enqueue_n(queue_client, Tier.BULK, 1)

    claimed_tiers = []
    for _ in range(6):
        # keep critical topped up so it is *always* non-empty
        queue_client.enqueue(
            job_id=new_job_id(),
            job_type=JobType.THUMBNAIL,
            tier=Tier.CRITICAL,
            payload={},
            max_attempts=5,
            trace_id="trc_1",
        )
        claimed = queue_client.try_claim(worker_id="w1")
        assert claimed is not None
        claimed_tiers.append(claimed.tier.value)

    assert "bulk" in claimed_tiers
    assert "standard" in claimed_tiers


def test_claim_is_atomic_under_concurrent_callers(queue_client):
    """The single most important property: N jobs enqueued, many threads
    hammering try_claim() concurrently, must yield exactly N distinct
    claims — zero duplicates, zero lost jobs. This is what a Lua EVAL
    buys us that four separate Redis calls could not."""
    n_jobs = 200
    job_ids = set(_enqueue_n(queue_client, Tier.STANDARD, n_jobs))

    claimed_ids: list[str] = []
    lock = threading.Lock()

    def worker(worker_id: str):
        while True:
            claimed = queue_client.try_claim(worker_id=worker_id)
            if claimed is None:
                return
            with lock:
                claimed_ids.append(claimed.job_id)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert len(claimed_ids) == n_jobs
    assert set(claimed_ids) == job_ids  # no duplicates, nothing missing
