"""Repository layer: every write here is a conditional UPDATE, never a
blind overwrite.

The concrete risk being guarded against: a worker's ack (which calls
`sync_status_from_redis` to record "completed") racing with the reconciler
noticing a stale `pending_enqueue` row for the *same* job and trying to
push it back to "queued". Whoever writes last wins with a naive UPDATE;
with `WHERE status NOT IN ('completed', 'failed')`, the terminal state
sticks and the stale writer's UPDATE simply matches zero rows.
"""

from __future__ import annotations

import datetime as dt
import json

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from mediaq.db.models import Job, JobRowStatus, MediaFile, User, UserTier

TERMINAL_STATUSES = (JobRowStatus.COMPLETED.value, JobRowStatus.FAILED.value)


class JobRepository:
    def __init__(self, session: Session):
        self.session = session

    def create_pending(
        self,
        job_id: str,
        user_id: str,
        tier: str,
        job_type: str,
        payload: dict,
        max_attempts: int,
        trace_id: str,
    ) -> Job:
        """Step 1 of the outbox-lite enqueue flow: commit this row *before*
        touching Redis at all. If the process dies right after this
        commit, the row sits in pending_enqueue and the reconciler
        (services/reconciler.py) will finish the job later — using the
        payload persisted here to reconstruct the Redis job hash, since in
        this failure mode Redis never saw the job at all."""
        job = Job(
            id=job_id,
            user_id=user_id,
            tier=tier,
            job_type=job_type,
            payload_json=json.dumps(payload),
            status=JobRowStatus.PENDING_ENQUEUE.value,
            max_attempts=max_attempts,
            trace_id=trace_id,
        )
        self.session.add(job)
        self.session.flush()
        return job

    def mark_queued(self, job_id: str) -> bool:
        """Step 2: after the Redis enqueue call has actually succeeded (or
        was confirmed idempotently already-present), flip the row forward.
        Only ever moves out of pending_enqueue — never overwrites a row
        that's already progressed further (e.g. a very fast worker
        finished the job before this call ran)."""
        result = self.session.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobRowStatus.PENDING_ENQUEUE.value)
            .values(status=JobRowStatus.QUEUED.value)
        )
        return result.rowcount > 0

    def sync_status_from_redis(
        self,
        job_id: str,
        status: str,
        attempt: int | None = None,
        last_error: str | None = None,
    ) -> bool:
        """Called by the worker after ack/nack, and by the reconciler when
        it checks on a stuck row. Never overwrites a terminal status —
        once completed or failed, the row is done, and a stray late update
        (e.g. from a reaped job's zombie worker, which the fencing token
        should already have stopped, but defence in depth costs nothing
        here) is simply ignored."""
        values: dict = {"status": status}
        if attempt is not None:
            values["attempt_count"] = attempt
        if last_error is not None:
            values["last_error"] = last_error

        result = self.session.execute(
            update(Job)
            .where(Job.id == job_id, Job.status.not_in(TERMINAL_STATUSES))
            .values(**values)
        )
        return result.rowcount > 0

    def mark_replayed(self, job_id: str) -> bool:
        """Explicit operator action (DLQ replay) — deliberately allowed to
        override a terminal 'failed' status, since that's the whole point
        of a replay. Unlike sync_status_from_redis, this is not a race
        that needs guarding against; it's an intentional reset."""
        result = self.session.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(status=JobRowStatus.QUEUED.value, attempt_count=0, last_error=None)
        )
        return result.rowcount > 0

    def get(self, job_id: str) -> Job | None:
        return self.session.get(Job, job_id)

    def list_stuck_pending_enqueue(self, older_than_seconds: int) -> list[Job]:
        cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=older_than_seconds)
        stmt = select(Job).where(
            Job.status == JobRowStatus.PENDING_ENQUEUE.value,
            Job.created_at < cutoff.replace(tzinfo=None),
        )
        return list(self.session.execute(stmt).scalars())

    def list_recent(self, limit: int = 50, status: str | None = None) -> list[Job]:
        stmt = select(Job).order_by(Job.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(Job.status == status)
        return list(self.session.execute(stmt).scalars())


class UserRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_or_create(self, user_id: str, tier: str = UserTier.FREE.value) -> User:
        user = self.session.get(User, user_id)
        if user is None:
            user = User(id=user_id, tier=tier)
            self.session.add(user)
            self.session.flush()
        return user


class MediaFileRepository:
    def __init__(self, session: Session):
        self.session = session

    def add(
        self,
        media_file_id: str,
        job_id: str,
        storage_key: str,
        file_type: str,
        variant: str,
        width: int | None = None,
        height: int | None = None,
        size_bytes: int | None = None,
    ) -> MediaFile:
        media_file = MediaFile(
            id=media_file_id,
            job_id=job_id,
            storage_key=storage_key,
            file_type=file_type,
            variant=variant,
            width=width,
            height=height,
            size_bytes=size_bytes,
        )
        self.session.add(media_file)
        self.session.flush()
        return media_file

    def list_for_job(self, job_id: str) -> list[MediaFile]:
        stmt = select(MediaFile).where(MediaFile.job_id == job_id)
        return list(self.session.execute(stmt).scalars())
