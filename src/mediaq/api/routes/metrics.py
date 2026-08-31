"""`GET /metrics` — deliberately outside `get_current_user`'s dependency,
unlike every other route in this API. Prometheus's scraper has no
concept of this project's API keys, and gating scrape endpoints behind
application auth is a common source of "why did monitoring silently go
dark" incidents; the standard mitigation (also used here, see
docker-compose.yml) is network isolation instead — only Prometheus's
container can reach this port.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from mediaq.api.deps import get_queue_admin, get_queue_client, get_settings
from mediaq.config import Settings
from mediaq.metrics import refresh_state_gauges, render_latest
from mediaq.queue.admin import QueueAdmin
from mediaq.queue.client import QueueClient

router = APIRouter(tags=["metrics"])

METRICS_ROLE = "api"


@router.get("/metrics")
def metrics_endpoint(
    admin: QueueAdmin = Depends(get_queue_admin),
    queue_client: QueueClient = Depends(get_queue_client),
    settings: Settings = Depends(get_settings),
) -> Response:
    # Pull-based: computed fresh from Redis on every scrape, same data
    # source `/admin/snapshot` uses for the dashboard — see
    # metrics.py's `refresh_state_gauges` docstring for why these are
    # Gauges set from one call site rather than incremented from many.
    snapshot = admin.system_snapshot()
    refresh_state_gauges(
        queue_depths=snapshot["queue_depths"],
        inflight_count=snapshot["inflight_count"],
        delayed_count=snapshot["delayed_count"],
        dlq_length=snapshot["dlq_length"],
        live_worker_count=len(queue_client.list_live_workers()),
    )
    body, content_type = render_latest(settings, METRICS_ROLE)
    return Response(content=body, media_type=content_type)
