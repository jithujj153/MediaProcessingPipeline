"""Upload endpoints: how a job actually enters the system.

Two paths, both ending at the same outbox-lite sequence (insert
pending_enqueue -> enqueue.lua -> mark_queued):

- `POST /uploads/presign` — the correct default. Returns a presigned PUT
  URL; the caller uploads bytes straight to MinIO, never through this
  process. Right for real traffic: the API's own memory/bandwidth is never
  in the path of a large file.
- `POST /uploads/proxy` — accepts the file bytes directly in the request
  body and uploads them to MinIO itself. Kept only because it removes a
  round trip the dashboard's drag-drop demo doesn't want to implement
  twice; the CLI and any real client use presign.

Either way, `tier` is never taken from the request — it comes from
`auth.AuthenticatedUser`, resolved from the caller's API key.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from mediaq.api.auth import AuthenticatedUser, get_current_user
from mediaq.api.deps import get_db_session, get_object_store, get_queue_client
from mediaq.api.schemas import PresignUploadRequest, PresignUploadResponse
from mediaq.db.repository import JobRepository, UserRepository
from mediaq.ids import new_job_id, new_trace_id
from mediaq.queue.client import QueueClient
from mediaq.queue.models import JobType
from mediaq.storage.keys import original_key
from mediaq.storage.object_store import ObjectStore

router = APIRouter(prefix="/uploads", tags=["uploads"])

PRESIGN_EXPIRY_SECONDS = 900


def _create_pending_job_row(
    session: Session,
    user: AuthenticatedUser,
    job_id: str,
    job_type: JobType,
    payload: dict,
    trace_id: str,
) -> None:
    UserRepository(session).get_or_create(user.user_id, tier=user.tier.value)
    JobRepository(session).create_pending(
        job_id=job_id,
        user_id=user.user_id,
        tier=user.tier.value,
        job_type=job_type.value,
        payload=payload,
        max_attempts=5,
        trace_id=trace_id,
    )
    session.commit()


def _enqueue_and_mark_queued(
    session: Session, queue_client: QueueClient, job_id: str, job_type, tier, payload, trace_id
) -> None:
    queue_client.enqueue(
        job_id=job_id,
        job_type=job_type,
        tier=tier,
        payload=payload,
        max_attempts=5,
        trace_id=trace_id,
    )
    JobRepository(session).mark_queued(job_id)
    session.commit()


@router.post("/presign", response_model=PresignUploadResponse)
def presign_upload(
    body: PresignUploadRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    queue_client: QueueClient = Depends(get_queue_client),
    object_store: ObjectStore = Depends(get_object_store),
    session: Session = Depends(get_db_session),
) -> PresignUploadResponse:
    job_id = new_job_id()
    trace_id = new_trace_id()
    storage_key = original_key(job_id, body.filename)
    payload = {
        "storage_key": storage_key,
        "content_type": body.content_type,
        "filename": body.filename,
    }

    # Outbox-lite step 1: durable row committed before Redis is touched at
    # all. If the process dies right here, the reconciler finishes this
    # job later using exactly this row.
    _create_pending_job_row(session, user, job_id, body.job_type, payload, trace_id)

    upload_url = object_store.presigned_put_url(
        storage_key, body.content_type, PRESIGN_EXPIRY_SECONDS
    )

    # Outbox-lite steps 2-3. Note this happens *before* the client has
    # actually uploaded anything — that's fine: the worker's download will
    # simply fail (and retry with backoff) until the object exists, which
    # is a normal, already-handled retryable failure, not a special case.
    _enqueue_and_mark_queued(
        session, queue_client, job_id, body.job_type, user.tier, payload, trace_id
    )

    return PresignUploadResponse(
        job_id=job_id,
        upload_url=upload_url,
        storage_key=storage_key,
        tier=user.tier,
        expires_in_seconds=PRESIGN_EXPIRY_SECONDS,
    )


@router.post("/proxy", response_model=PresignUploadResponse)
async def proxy_upload(
    file: UploadFile = File(...),
    job_type: JobType = Form(JobType.THUMBNAIL),
    user: AuthenticatedUser = Depends(get_current_user),
    queue_client: QueueClient = Depends(get_queue_client),
    object_store: ObjectStore = Depends(get_object_store),
    session: Session = Depends(get_db_session),
) -> PresignUploadResponse:
    if not file.filename:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "file must have a filename")

    job_id = new_job_id()
    trace_id = new_trace_id()
    storage_key = original_key(job_id, file.filename)
    content_type = file.content_type or "application/octet-stream"
    payload = {"storage_key": storage_key, "content_type": content_type, "filename": file.filename}

    _create_pending_job_row(session, user, job_id, job_type, payload, trace_id)

    body = await file.read()
    object_store.upload_bytes(storage_key, body, content_type)

    _enqueue_and_mark_queued(session, queue_client, job_id, job_type, user.tier, payload, trace_id)

    return PresignUploadResponse(
        job_id=job_id, upload_url="", storage_key=storage_key, tier=user.tier, expires_in_seconds=0
    )
