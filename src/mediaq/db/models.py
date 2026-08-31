"""SQLAlchemy models: the durable, queryable record of every job, mirroring
(but not duplicating the authority of) what's in Redis.

Redis is the source of truth for "what should a worker do right now" —
it's fast and holds the live queue/in-flight/delayed state. Postgres is the
source of truth for "what happened, ever" — it survives a `FLUSHALL`,
supports arbitrary SQL queries for the dashboard/reporting, and is where
`pending_enqueue` rows live while the outbox-lite reconciler (Phase 3,
services/reconciler.py) makes sure every job that was ever accepted by the
API actually made it into Redis.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum

from sqlalchemy import ForeignKey, Index, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class UserTier(StrEnum):
    FREE = "free"
    PREMIUM = "premium"


class JobRowStatus(StrEnum):
    """Mirrors mediaq.queue.models.JobStatus plus one Postgres-only state:
    PENDING_ENQUEUE exists between "the API accepted this upload" and "this
    job is durably in Redis" — the exact gap the outbox-lite pattern
    exists to close. It is never a status Redis itself uses."""

    PENDING_ENQUEUE = "pending_enqueue"
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    RETRY_SCHEDULED = "retry_scheduled"


class User(Base):
    """Deliberately simplified — this project is about the queue, not a
    real identity system. tier is what determines which Redis priority
    queue a user's jobs land in (see api/auth.py in Phase 5)."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tier: Mapped[str] = mapped_column(String(16), nullable=False, default=UserTier.FREE.value)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())

    jobs: Mapped[list[Job]] = relationship(back_populates="user")


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # matches Redis job_id
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    tier: Mapped[str] = mapped_column(String(16), nullable=False)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # The full Redis job payload, persisted here too — not just "for
    # completeness", but so the reconciler can reconstruct the Redis job
    # hash from scratch for a row that got committed to Postgres but never
    # made it into Redis at all before the process crashed. Without this,
    # the reconciler would have nothing to re-enqueue *with*.
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=JobRowStatus.PENDING_ENQUEUE.value
    )
    attempt_count: Mapped[int] = mapped_column(nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(nullable=False, default=5)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    user: Mapped[User] = relationship(back_populates="jobs")
    media_files: Mapped[list[MediaFile]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_jobs_status_created_at", "status", "created_at"),
        Index("ix_jobs_user_id", "user_id"),
    )


class MediaFile(Base):
    """One row per stored object — the original upload, plus one row per
    derivative produced by a worker (thumbnail, resize, ...). `storage_key`
    is deterministic (see storage/keys.py) so reprocessing a job overwrites
    the same object instead of accumulating duplicates."""

    __tablename__ = "media_files"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    file_type: Mapped[str] = mapped_column(String(32), nullable=False)  # e.g. image/jpeg
    variant: Mapped[str] = mapped_column(
        String(32), nullable=False
    )  # original | thumbnail | 480p | ...
    width: Mapped[int | None] = mapped_column(nullable=True)
    height: Mapped[int | None] = mapped_column(nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())

    job: Mapped[Job] = relationship(back_populates="media_files")

    __table_args__ = (Index("ix_media_files_job_id", "job_id"),)
