"""The queue client: the one object every producer/worker/service talks to.

Phase 1 covers enqueue + claim (this file). ack/nack/heartbeat/reap/promote
are added in Phase 2 (see the "Reliability" section below) once backoff and
fencing-token semantics exist — the file grows in the same order the
project was built, which docs/LEARNING_PATH.md walks through explicitly.
"""

from __future__ import annotations

import json

from redis import Redis

from mediaq.clock import now_ms
from mediaq.config import Settings
from mediaq.errors import InvalidTierError, QueueFullError
from mediaq.ids import new_claim_token
from mediaq.queue.keys import QueueKeys
from mediaq.queue.models import ClaimedJob, JobType, Tier
from mediaq.queue.scripts import ScriptRegistry


class QueueClient:
    def __init__(self, redis: Redis, settings: Settings):
        self.redis = redis
        self.settings = settings
        self.keys = QueueKeys(prefix=settings.redis_key_prefix)
        self.scripts = ScriptRegistry()
        self._tiers: list[str] = list(settings.tiers)
        self._weights: list[int] = [settings.tier_weights[t] for t in self._tiers]

    # ------------------------------------------------------------------
    # Enqueue
    # ------------------------------------------------------------------

    def enqueue(
        self,
        job_id: str,
        job_type: JobType,
        tier: Tier,
        payload: dict,
        max_attempts: int,
        trace_id: str,
    ) -> bool:
        """Returns True if newly enqueued, False if job_id already existed
        (idempotent — safe to call again after an uncertain prior attempt,
        e.g. from the reconciler in Phase 3)."""
        if tier.value not in self._tiers:
            raise InvalidTierError(tier.value, tuple(self._tiers))

        depth = self.queue_depth(tier.value)
        if depth >= self.settings.max_queue_depth_per_tier:
            raise QueueFullError(tier.value, depth, self.settings.max_queue_depth_per_tier)

        script = self.scripts.get("enqueue")
        keys = [
            self.keys.job(job_id),
            self.keys.queue(tier.value),
            self.keys.wake(),
        ]
        args = [
            job_id,
            job_type.value,
            tier.value,
            json.dumps(payload),
            str(max_attempts),
            str(now_ms(self.redis)),
            trace_id,
            "1",
        ]
        result = script.execute(self.redis, keys, args)
        return bool(result)

    # ------------------------------------------------------------------
    # Claim (the real, weighted, atomic path)
    # ------------------------------------------------------------------

    def try_claim(self, worker_id: str) -> ClaimedJob | None:
        """One non-blocking attempt across all tiers. Returns None if every
        tier was empty at that instant."""
        script = self.scripts.get("claim")
        keys = [
            self.keys.wrr_cursor(),
            self.keys.inflight_deadlines(),
            *[self.keys.queue(t) for t in self._tiers],
        ]
        args = [
            str(now_ms(self.redis)),
            worker_id,
            new_claim_token(),
            str(self.settings.visibility_timeout_seconds * 1000),
            self.keys.job_key_prefix(),
            str(len(self._tiers)),
            *[str(w) for w in self._weights],
        ]
        result = script.execute(self.redis, keys, args)
        if result is None:
            return None
        return _parse_claim_result(result)

    def claim(self, worker_id: str, block_seconds: int | None = None) -> ClaimedJob | None:
        """The method workers actually call in their loop: try immediately,
        and if every tier is empty, park on the wake doorbell (so we're not
        burning CPU on a tight poll loop) before trying once more.

        This is the corrected replacement for BRPOPLPUSH-on-one-queue: real
        blocking behaviour, real weighted priority, both at once."""
        claimed = self.try_claim(worker_id)
        if claimed is not None:
            return claimed

        timeout = block_seconds if block_seconds is not None else self.settings.claim_block_seconds
        self.redis.blpop(self.keys.wake(), timeout=timeout)
        return self.try_claim(worker_id)

    # ------------------------------------------------------------------
    # Naive contrast path — deliberately kept for the learning doc
    # ------------------------------------------------------------------

    def claim_simple(self, tier: Tier, worker_id: str, timeout: int = 5) -> str | None:
        """The textbook BLMOVE reliable-queue pattern, against exactly one
        tier's queue. Demonstrates why this alone cannot implement priority
        across tiers: BLMOVE blocks on a single source key, so there is no
        way to express "check critical 3x as often as bulk" without either
        running three separate blocking calls that race unpredictably, or
        moving selection logic server-side — which is what claim() does.

        Returns the raw job_id (not a fenced claim) since this path is not
        wired into ack/nack/reap at all; it exists purely to be run
        side-by-side with claim() in the learning material."""
        return self.redis.blmove(
            self.keys.queue(tier.value),
            self.keys.simple_inflight(worker_id),
            timeout,
            src="RIGHT",
            dest="LEFT",
        )

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def queue_depth(self, tier: str) -> int:
        return self.redis.llen(self.keys.queue(tier))

    def queue_depths(self) -> dict[str, int]:
        return {t: self.queue_depth(t) for t in self._tiers}

    def inflight_count(self) -> int:
        return self.redis.zcard(self.keys.inflight_deadlines())

    def delayed_count(self) -> int:
        return self.redis.zcard(self.keys.delayed())

    def dlq_length(self) -> int:
        return self.redis.llen(self.keys.dlq())

    def get_job_hash(self, job_id: str) -> dict[str, str]:
        return self.redis.hgetall(self.keys.job(job_id))


def _parse_claim_result(result: list) -> ClaimedJob:
    job_id, job_type, tier, payload_json, attempt, max_attempts, claim_token, trace_id, schema_version = result
    return ClaimedJob(
        job_id=job_id,
        job_type=JobType(job_type),
        tier=Tier(tier),
        payload=json.loads(payload_json),
        attempt=int(attempt),
        max_attempts=int(max_attempts),
        claim_token=claim_token,
        trace_id=trace_id,
        schema_version=int(schema_version),
    )
