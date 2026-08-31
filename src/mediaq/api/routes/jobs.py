"""Job status lookup.

Redis is checked first (it's the live source of truth for attempt/status
while a job is active) and Postgres fills in what Redis doesn't have:
ownership, timestamps, and the list of derivative media files once a job
completes. A job that's aged out of active use is still fully answerable
from Postgres alone.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from mediaq.api.auth import AuthenticatedUser, get_current_user
from mediaq.api.deps import get_db_session, get_object_store, get_queue_client
from mediaq.api.schemas import JobStatusResponse, MediaFileOut
from mediaq.db.repository import JobRepository, MediaFileRepository
from mediaq.queue.client import QueueClient
from mediaq.storage.object_store import ObjectStore

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/{job_id}", response_model=JobStatusResponse)
def get_job(
    job_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    queue_client: QueueClient = Depends(get_queue_client),
    object_store: ObjectStore = Depends(get_object_store),
    session: Session = Depends(get_db_session),
) -> JobStatusResponse:
    job_row = JobRepository(session).get(job_id)
    if job_row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    if job_row.user_id != user.user_id:
        # Ownership, not tier, gates visibility — a critical-tier caller
        # doesn't get to see a standard-tier caller's jobs just because
        # its own tier ranks higher.
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not your job")

    job_hash = queue_client.get_job_hash(job_id)
    live_status = job_hash.get("status")
    live_attempt = job_hash.get("attempt")

    media_files = MediaFileRepository(session).list_for_job(job_id)

    return JobStatusResponse(
        job_id=job_row.id,
        status=live_status or job_row.status,
        tier=job_row.tier,
        job_type=job_row.job_type,
        attempt=int(live_attempt) if live_attempt is not None else job_row.attempt_count,
        max_attempts=job_row.max_attempts,
        last_error=job_hash.get("last_error") or job_row.last_error,
        created_at=job_row.created_at,
        updated_at=job_row.updated_at,
        media_files=[
            MediaFileOut(
                variant=m.variant,
                url=object_store.public_url(m.storage_key),
                content_type=m.file_type,
                width=m.width,
                height=m.height,
                size_bytes=m.size_bytes,
            )
            for m in media_files
        ],
    )
