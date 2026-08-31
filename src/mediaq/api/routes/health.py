"""Liveness vs readiness, deliberately kept distinct.

`/health/live` answers "is the process running at all" and never touches a
dependency — a container orchestrator should never restart the API just
because Redis had a blip. `/health/ready` answers "can this instance
actually serve traffic right now" and does touch Redis/Postgres, which is
what a load balancer or `docker compose`'s `depends_on: condition:
service_healthy` should be checking instead.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

router = APIRouter(tags=["health"])


@router.get("/health/live")
def liveness() -> dict:
    return {"status": "ok"}


@router.get("/health/ready")
def readiness(request: Request, response: Response) -> dict:
    checks: dict[str, bool] = {}

    try:
        request.app.state.queue_client.redis.ping()
        checks["redis"] = True
    except Exception:
        checks["redis"] = False

    try:
        with request.app.state.session_factory() as session:
            session.execute(text("SELECT 1"))
        checks["postgres"] = True
    except Exception:
        checks["postgres"] = False

    ready = all(checks.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if ready else "not_ready", "checks": checks}
