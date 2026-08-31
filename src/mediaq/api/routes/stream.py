"""Server-Sent Events: the dashboard's live queue-depth/worker feed.

SSE, not a WebSocket: the dashboard only ever needs one direction (server
-> client) of "here's the latest snapshot", so plain `text/event-stream`
over ordinary HTTP is simpler than a WebSocket handshake and — critically —
degrades gracefully behind reverse proxies that buffer responses, as long
as buffering is explicitly disabled (`X-Accel-Buffering: no`,
nginx-specific but harmless elsewhere) and the connection isn't compressed,
both handled below. No SSE library needed: it's just a specific
content-type and a `data: <json>\n\n`-framed text stream, which
`StreamingResponse` already does everything necessary for.
"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from mediaq.api.auth import get_current_user
from mediaq.queue.admin import QueueAdmin

router = APIRouter(tags=["stream"])

STREAM_INTERVAL_SECONDS = 1.0


def _format_sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/stream/stats", dependencies=[Depends(get_current_user)])
async def stream_stats(request: Request) -> StreamingResponse:
    queue_client = request.app.state.queue_client
    admin = QueueAdmin(queue_client)

    async def event_generator():
        while True:
            if await request.is_disconnected():
                break
            snapshot = admin.system_snapshot()
            snapshot["live_workers"] = queue_client.list_live_workers()
            yield _format_sse("snapshot", snapshot)
            await asyncio.sleep(STREAM_INTERVAL_SECONDS)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
