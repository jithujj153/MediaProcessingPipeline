"""The job envelope: the one payload shape every producer and consumer in
the system agrees on.

`schema_version` exists from day one even though there is only one version
right now — adding a field later (or changing payload semantics) without a
version tag means you cannot tell an old job that's been sitting in a queue
for an hour from a new one, which turns "small schema change" into
"downtime while the queue drains."
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1


class Tier(StrEnum):
    CRITICAL = "critical"
    STANDARD = "standard"
    BULK = "bulk"


class JobStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"  # exhausted retries, sitting in the DLQ
    RETRY_SCHEDULED = "retry_scheduled"  # in the delayed set, waiting on backoff


class JobType(StrEnum):
    THUMBNAIL = "thumbnail"
    RESIZE = "resize"
    TRANSCODE = "transcode"  # stretch: ffmpeg, seam only for now


class JobEnvelope(BaseModel):
    """In-memory representation of a job. Redis stores this flattened into
    a hash (see to_hash_fields/from_hash) — never as one JSON blob — so that
    individual fields (status, attempt, claim_token) can be updated
    atomically and cheaply without a read-modify-write round trip."""

    schema_version: int = SCHEMA_VERSION
    job_id: str
    job_type: JobType
    tier: Tier
    payload: dict[str, Any] = Field(default_factory=dict)
    status: JobStatus = JobStatus.QUEUED
    attempt: int = 0
    max_attempts: int = 5
    claim_token: str = ""
    worker_id: str = ""
    trace_id: str = ""
    last_error: str = ""
    created_at_ms: int = 0
    updated_at_ms: int = 0

    def to_hash_fields(self) -> dict[str, str]:
        """Flatten to the string->string mapping Redis HSET expects."""
        return {
            "schema_version": str(self.schema_version),
            "job_id": self.job_id,
            "job_type": self.job_type.value,
            "tier": self.tier.value,
            "payload": json.dumps(self.payload),
            "status": self.status.value,
            "attempt": str(self.attempt),
            "max_attempts": str(self.max_attempts),
            "claim_token": self.claim_token,
            "worker_id": self.worker_id,
            "trace_id": self.trace_id,
            "last_error": self.last_error,
            "created_at_ms": str(self.created_at_ms),
            "updated_at_ms": str(self.updated_at_ms),
        }

    @classmethod
    def from_hash(cls, fields: dict[str, str]) -> JobEnvelope:
        return cls(
            schema_version=int(fields.get("schema_version", SCHEMA_VERSION)),
            job_id=fields["job_id"],
            job_type=JobType(fields["job_type"]),
            tier=Tier(fields["tier"]),
            payload=json.loads(fields.get("payload") or "{}"),
            status=JobStatus(fields.get("status", JobStatus.QUEUED)),
            attempt=int(fields.get("attempt", 0)),
            max_attempts=int(fields.get("max_attempts", 5)),
            claim_token=fields.get("claim_token", ""),
            worker_id=fields.get("worker_id", ""),
            trace_id=fields.get("trace_id", ""),
            last_error=fields.get("last_error", ""),
            created_at_ms=int(fields.get("created_at_ms", 0)),
            updated_at_ms=int(fields.get("updated_at_ms", 0)),
        )


class ClaimedJob(BaseModel):
    """What claim() hands back to a worker: an envelope plus the fencing
    token the worker must present again on every ack/nack/heartbeat call."""

    job_id: str
    job_type: JobType
    tier: Tier
    payload: dict[str, Any]
    attempt: int
    max_attempts: int
    claim_token: str
    trace_id: str
    schema_version: int
