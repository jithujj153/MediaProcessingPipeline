"""Dead-letter queue inspection and replay.

Kept as a thin, separate facade over QueueClient rather than folding this
directly into the API routes: the DLQ is the one part of the system an
operator (or, in this project, you demoing it) needs to *look inside*, not
just measure. Giving it its own small module makes "how do I inspect/replay
dead-lettered jobs" answerable by reading one file.
"""

from __future__ import annotations

from mediaq.queue.client import QueueClient
from mediaq.queue.models import JobEnvelope


class DlqInspector:
    def __init__(self, queue_client: QueueClient):
        self.queue_client = queue_client

    def length(self) -> int:
        return self.queue_client.dlq_length()

    def list_entries(self, limit: int = 50) -> list[JobEnvelope]:
        """Peek without removing — LRANGE is non-destructive, unlike the
        LPOP a naive "just read the queue" implementation might reach for."""
        job_ids = self.queue_client.peek_dlq(limit)
        entries = []
        for job_id in job_ids:
            fields = self.queue_client.get_job_hash(job_id)
            if fields:
                entries.append(JobEnvelope.from_hash(fields))
        return entries

    def replay(self, job_id: str) -> str:
        """Re-enqueues a dead-lettered job with attempt reset to 0.
        Returns 'replayed', 'not_found', or 'job_missing'."""
        return self.queue_client.replay_from_dlq(job_id)

    def replay_all(self, limit: int = 1000) -> dict[str, int]:
        job_ids = self.queue_client.peek_dlq(limit)
        outcomes: dict[str, int] = {}
        for job_id in job_ids:
            outcome = self.replay(job_id)
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
        return outcomes
