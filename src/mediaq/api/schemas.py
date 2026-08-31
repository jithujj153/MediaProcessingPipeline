"""Request/response shapes for the HTTP API.

Kept separate from `queue/models.py`: those model what's stored, these
model what's exposed over the wire, and the two are allowed to diverge
(e.g. a client never needs or should set `claim_token`).
"""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field

from mediaq.queue.models import JobType, Tier


class PresignUploadRequest(BaseModel):
    filename: str
    content_type: str = "application/octet-stream"
    job_type: JobType = JobType.THUMBNAIL


class PresignUploadResponse(BaseModel):
    job_id: str
    upload_url: str
    storage_key: str
    tier: Tier
    expires_in_seconds: int


class MediaFileOut(BaseModel):
    variant: str
    url: str
    content_type: str
    width: int | None = None
    height: int | None = None
    size_bytes: int | None = None


class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    tier: str
    job_type: str
    attempt: int
    max_attempts: int
    last_error: str | None = None
    created_at: dt.datetime | None = None
    updated_at: dt.datetime | None = None
    media_files: list[MediaFileOut] = Field(default_factory=list)


class QueueDepthsResponse(BaseModel):
    queue_depths: dict[str, int]
    inflight_count: int
    delayed_count: int
    dlq_length: int
    live_workers: dict[str, int]


class DlqEntryResponse(BaseModel):
    job_id: str
    job_type: str
    tier: str
    attempt: int
    max_attempts: int
    last_error: str
    trace_id: str


class ReplayResponse(BaseModel):
    job_id: str
    outcome: str


class ReplayAllResponse(BaseModel):
    outcomes: dict[str, int]


class RecentJobOut(BaseModel):
    job_id: str
    status: str
    tier: str
    job_type: str
    attempt_count: int
    created_at: dt.datetime
    updated_at: dt.datetime


class ChaosSimulateCrashResponse(BaseModel):
    job_id: str | None
    reap_outcome: str | None
