"""Every Redis key name used by the queue, in one place.

Scattering `f"mediaq:q:{tier}"`-style string literals across the codebase is
how you end up with a typo silently creating a second, unrelated queue.
Centralising key construction here means renaming the namespace, adding a
tier, or auditing "what does this system actually store in Redis" are each
a five-second job.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class QueueKeys:
    prefix: str

    def queue(self, tier: str) -> str:
        return f"{self.prefix}:q:{tier}"

    def wake(self) -> str:
        """A list purely used as a doorbell: enqueue pushes a token here so
        an idle worker blocking on BLMOVE wakes immediately instead of
        polling, while the actual weighted-priority selection happens
        separately in claim.lua. See queue/client.py for how the two
        combine."""
        return f"{self.prefix}:q:wake"

    def job(self, job_id: str) -> str:
        return f"{self.prefix}:job:{job_id}"

    def job_key_prefix(self) -> str:
        """The concatenation prefix used *inside* Lua scripts to build a
        job's hash key from a job_id discovered at runtime (e.g. after a
        list pop). Must stay in sync with job()."""
        return f"{self.prefix}:job:"

    def inflight_deadlines(self) -> str:
        """Sorted set: member=job_id, score=visibility deadline (epoch ms).
        This is what makes crash recovery possible — see reap.lua."""
        return f"{self.prefix}:inflight:deadlines"

    def delayed(self) -> str:
        """Sorted set: member=job_id, score=ready_at (epoch ms) for jobs
        waiting out their backoff before their next attempt."""
        return f"{self.prefix}:delayed"

    def dlq(self) -> str:
        """List of job_ids that exhausted max_attempts."""
        return f"{self.prefix}:dlq"

    def wrr_cursor(self) -> str:
        """Monotonic counter driving weighted round-robin tier selection in
        claim.lua. A plain INCR — deliberately not reset, so behaviour is
        identical whether one worker or a hundred are calling claim()."""
        return f"{self.prefix}:wrr:cursor"

    def simple_inflight(self, worker_id: str) -> str:
        """Used only by claim_simple(), the deliberately-naive single-queue
        BLMOVE demo kept for contrast with the real WRR claim path."""
        return f"{self.prefix}:simple:inflight:{worker_id}"

    def worker_heartbeat(self, worker_id: str) -> str:
        """A short-TTL key each worker child touches every claim-loop
        iteration, independent of any job it may be holding. This is what
        lets the dashboard's worker panel show "which workers are alive
        and how recently" without any OS-level process visibility — useful
        precisely because the API and worker pool are separate containers
        that can't see each other's process tables."""
        return f"{self.prefix}:workers:{worker_id}"

    def worker_registry_pattern(self) -> str:
        return f"{self.prefix}:workers:*"
