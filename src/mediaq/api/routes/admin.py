"""Operator/dashboard routes: queue depths, in-flight/DLQ inspection, and
DLQ replay.

Deliberately gated only by "any valid API key", not a separate admin role
— this is a portfolio demo, not a multi-tenant SaaS, and the plan calls
for "DLQ inspection demonstrable" as a checklist item the dashboard
satisfies directly against these routes. A real deployment would add an
`is_admin` claim to the API key entry and check it here.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from mediaq.api.auth import get_current_user
from mediaq.api.deps import get_db_session, get_dlq_inspector, get_queue_admin, get_queue_client
from mediaq.api.schemas import (
    DlqEntryResponse,
    QueueDepthsResponse,
    RecentJobOut,
    ReplayAllResponse,
    ReplayResponse,
)
from mediaq.db.repository import JobRepository
from mediaq.queue.admin import QueueAdmin
from mediaq.queue.client import QueueClient
from mediaq.queue.dlq import DlqInspector

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(get_current_user)])


@router.get("/snapshot", response_model=QueueDepthsResponse)
def snapshot(
    admin: QueueAdmin = Depends(get_queue_admin),
    queue_client: QueueClient = Depends(get_queue_client),
) -> QueueDepthsResponse:
    data = admin.system_snapshot()
    return QueueDepthsResponse(**data, live_workers=queue_client.list_live_workers())


@router.get("/jobs", response_model=list[RecentJobOut])
def recent_jobs(
    limit: int = 50, status_filter: str | None = None, session: Session = Depends(get_db_session)
):
    rows = JobRepository(session).list_recent(limit=limit, status=status_filter)
    return [
        RecentJobOut(
            job_id=r.id,
            status=r.status,
            tier=r.tier,
            job_type=r.job_type,
            attempt_count=r.attempt_count,
            created_at=r.created_at,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.get("/dlq", response_model=list[DlqEntryResponse])
def list_dlq(limit: int = 50, dlq: DlqInspector = Depends(get_dlq_inspector)):
    entries = dlq.list_entries(limit=limit)
    return [
        DlqEntryResponse(
            job_id=e.job_id,
            job_type=e.job_type.value,
            tier=e.tier.value,
            attempt=e.attempt,
            max_attempts=e.max_attempts,
            last_error=e.last_error,
            trace_id=e.trace_id,
        )
        for e in entries
    ]


@router.post("/dlq/{job_id}/replay", response_model=ReplayResponse)
def replay_one(job_id: str, dlq: DlqInspector = Depends(get_dlq_inspector)):
    outcome = dlq.replay(job_id)
    if outcome == "not_found":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found in DLQ")
    return ReplayResponse(job_id=job_id, outcome=outcome)


@router.post("/dlq/replay-all", response_model=ReplayAllResponse)
def replay_all(limit: int = 1000, dlq: DlqInspector = Depends(get_dlq_inspector)):
    return ReplayAllResponse(outcomes=dlq.replay_all(limit=limit))
