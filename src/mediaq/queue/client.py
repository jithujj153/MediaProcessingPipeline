"""The queue client: the one object every producer/worker/service talks to.

Phase 1 covers enqueue + claim (this file). ack/nack/heartbeat/reap/promote
are added in Phase 2 (see the "Reliability" section below) once backoff and
fencing-token semantics exist — the file grows in the same order the
project was built, which docs/LEARNING_PATH.md walks through explicitly.
"""

from __future__ import annotations

import contextlib
import json

from redis import Redis
from redis.exceptions import TimeoutError as RedisTimeoutError

from mediaq.clock import now_ms
from mediaq.config import Settings
from mediaq.errors import InvalidTierError, QueueFullError
from mediaq.ids import new_claim_token
from mediaq.queue.backoff import compute_ready_at_ms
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
        # redis-py sizes the client-side socket read timeout very close to
        # the BLPOP command timeout itself. Under any scheduling jitter
        # between the client and server (GIL contention, a busy host,
        # Windows' coarser timer granularity) the socket can time out
        # client-side a few milliseconds before Redis would have replied
        # with its own nil timeout — this is indistinguishable from
        # "nothing woke us up in time" and must not crash the claim loop.
        with contextlib.suppress(RedisTimeoutError):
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
    # Reliability: ack, nack, heartbeat, delayed promotion, reap, DLQ replay
    # ------------------------------------------------------------------

    def ack(self, job_id: str, claim_token: str) -> bool:
        """Marks a job completed. Returns False (fenced) if claim_token no
        longer matches — meaning the reaper already reassigned this job to
        someone else while this worker was still (too slowly) finishing
        it. The caller should treat False as "discard your result, do not
        retry, do not error" — see errors.FencingTokenMismatchError."""
        script = self.scripts.get("ack")
        keys = [self.keys.job(job_id), self.keys.inflight_deadlines()]
        args = [job_id, claim_token, str(now_ms(self.redis))]
        result = script.execute(self.redis, keys, args)
        return result == "ok"

    def nack(self, job_id: str, claim_token: str, error_message: str) -> str:
        """Reports a failed attempt. Returns 'retry_scheduled',
        'dead_lettered', or 'fenced'."""
        current_time_ms = now_ms(self.redis)
        job_hash = self.get_job_hash(job_id)
        attempt = int(job_hash.get("attempt", 1))
        ready_at_ms = compute_ready_at_ms(
            current_time_ms,
            attempt,
            self.settings.backoff_base_seconds,
            self.settings.backoff_cap_seconds,
        )

        script = self.scripts.get("nack")
        keys = [
            self.keys.job(job_id),
            self.keys.inflight_deadlines(),
            self.keys.delayed(),
            self.keys.dlq(),
        ]
        args = [job_id, claim_token, str(current_time_ms), str(ready_at_ms), error_message[:500]]
        return script.execute(self.redis, keys, args)

    def heartbeat(self, job_id: str, claim_token: str) -> bool:
        """Extends a job's visibility deadline. Called periodically by a
        worker while it's still actively processing (worker/heartbeat.py),
        so long-running jobs aren't falsely reaped."""
        current_time_ms = now_ms(self.redis)
        new_deadline = current_time_ms + self.settings.visibility_timeout_seconds * 1000
        script = self.scripts.get("heartbeat")
        keys = [self.keys.job(job_id), self.keys.inflight_deadlines()]
        args = [job_id, claim_token, str(new_deadline), str(current_time_ms)]
        result = script.execute(self.redis, keys, args)
        return result == "ok"

    def promote_delayed(self, batch_size: int = 500) -> int:
        """Moves jobs whose backoff has elapsed back onto their tier
        queue. Called on a ~1s loop by services/delayed_poller.py."""
        script = self.scripts.get("promote_delayed")
        keys = [self.keys.delayed(), self.keys.wake()]
        args = [
            str(now_ms(self.redis)),
            self.keys.job_key_prefix(),
            f"{self.settings.redis_key_prefix}:q:",
            str(batch_size),
        ]
        return int(script.execute(self.redis, keys, args))

    def reap_expired(self, batch_size: int = 500) -> list[str]:
        """Finds in-flight jobs past their visibility deadline (presumed
        crashed worker) and either reschedules or dead-letters them. Called
        on a loop by services/reaper.py. Returns "{job_id}:{outcome}"
        strings for logging/metrics."""
        script = self.scripts.get("reap")
        keys = [self.keys.inflight_deadlines(), self.keys.delayed(), self.keys.dlq()]
        args = [
            str(now_ms(self.redis)),
            self.keys.job_key_prefix(),
            str(batch_size),
            str(self.settings.backoff_base_seconds * 1000),
            str(self.settings.backoff_cap_seconds * 1000),
            "reaper: visibility timeout exceeded, worker presumed crashed",
        ]
        return script.execute(self.redis, keys, args)

    def dead_letter(self, job_id: str, claim_token: str, error_message: str) -> str:
        """Unconditionally dead-letters a job (see dead_letter.lua) — for
        failures that should never be retried, like errors.UnsafeMediaError,
        as opposed to nack()'s normal retry-with-backoff path."""
        script = self.scripts.get("dead_letter")
        keys = [self.keys.job(job_id), self.keys.inflight_deadlines(), self.keys.dlq()]
        args = [job_id, claim_token, str(now_ms(self.redis)), error_message[:500]]
        return script.execute(self.redis, keys, args)

    def replay_from_dlq(self, job_id: str) -> str:
        """Admin operation: re-enqueues a dead-lettered job with attempt
        reset to 0. Returns 'replayed', 'not_found', or 'job_missing'."""
        script = self.scripts.get("replay_dlq")
        keys = [self.keys.dlq(), self.keys.job(job_id)]
        args = [job_id, f"{self.settings.redis_key_prefix}:q:", str(now_ms(self.redis))]
        return script.execute(self.redis, keys, args)

    def peek_dlq(self, limit: int = 50) -> list[str]:
        return self.redis.lrange(self.keys.dlq(), 0, limit - 1)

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

    # ------------------------------------------------------------------
    # Worker liveness (for the dashboard's worker panel, and the
    # simulate-worker-crash chaos endpoint's choice of which job to hit)
    # ------------------------------------------------------------------

    def touch_worker_heartbeat(self, worker_id: str, ttl_seconds: int = 10) -> None:
        self.redis.set(
            self.keys.worker_heartbeat(worker_id), str(now_ms(self.redis)), ex=ttl_seconds
        )

    def list_live_workers(self) -> dict[str, int]:
        """worker_id -> last-heartbeat epoch-ms, for every worker whose
        heartbeat key hasn't yet expired. A worker that's crashed or
        stopped simply ages out of this dict on its own after
        `ttl_seconds`, no explicit deregistration needed."""
        keys = list(self.redis.scan_iter(match=self.keys.worker_registry_pattern(), count=100))
        if not keys:
            return {}
        prefix_len = len(f"{self.settings.redis_key_prefix}:workers:")
        values = self.redis.mget(keys)
        return {
            key[prefix_len:]: int(value)
            for key, value in zip(keys, values, strict=False)
            if value is not None
        }

    # ------------------------------------------------------------------
    # Chaos (API-safe simulation, decoupled from OS-level process access)
    # ------------------------------------------------------------------

    def force_expire_one_inflight_job(self) -> str | None:
        """Picks an arbitrary currently-in-flight job and rewrites its
        visibility deadline into the past, so the very next reaper tick
        treats it exactly as it would a job whose worker was really
        SIGKILLed. Used by the API's env-gated chaos endpoint: the API and
        worker pool are separate containers/processes, so there is no OS
        process for the API to actually kill — this reaches the identical
        reap.lua code path without needing that access. The real
        OS-level SIGKILL chaos test lives in tests/chaos/, not here.
        Returns the affected job_id, or None if nothing is in flight."""
        # redis-py's zrandmember (like the server itself) returns a bare
        # string when called without `count`, but fakeredis's emulation
        # returns a single-element list instead — normalise both here
        # rather than let that difference leak into every caller.
        result = self.redis.zrandmember(self.keys.inflight_deadlines())
        job_id = (result[0] if result else None) if isinstance(result, list) else result
        if not job_id:
            return None
        self.redis.zadd(self.keys.inflight_deadlines(), {job_id: 1})
        return job_id


def _parse_claim_result(result: list) -> ClaimedJob:
    (
        job_id,
        job_type,
        tier,
        payload_json,
        attempt,
        max_attempts,
        claim_token,
        trace_id,
        schema_version,
    ) = result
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
