"""Operational read/write helpers that don't belong on the hot path.

Anything a human (or the dashboard, on a human's behalf) would want to do —
"show me this job's full state", "how deep is each queue", "how many jobs
are in flight right now" — lives here rather than being scattered as ad hoc
Redis calls inside API route handlers.
"""

from __future__ import annotations

from mediaq.queue.client import QueueClient
from mediaq.queue.models import JobEnvelope


class QueueAdmin:
    def __init__(self, queue_client: QueueClient):
        self.queue_client = queue_client

    def job_detail(self, job_id: str) -> JobEnvelope | None:
        fields = self.queue_client.get_job_hash(job_id)
        if not fields:
            return None
        return JobEnvelope.from_hash(fields)

    def system_snapshot(self) -> dict:
        """Everything the dashboard's stats panel needs in one call."""
        return {
            "queue_depths": self.queue_client.queue_depths(),
            "inflight_count": self.queue_client.inflight_count(),
            "delayed_count": self.queue_client.delayed_count(),
            "dlq_length": self.queue_client.dlq_length(),
        }
