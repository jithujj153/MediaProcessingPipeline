"""FastAPI app factory + lifespan.

Every process-level resource (Redis connection, SQLAlchemy engine, S3
client) is built exactly once here, in the lifespan, and stashed on
`app.state` — the same "construct after process start, never before"
discipline `worker/child.py` and `db/engine.py` already apply to worker
processes applies equally to the API process. `create_app()` rather than
a bare module-level `app = FastAPI()` exists so tests can build multiple
independently-configured instances (different `Settings`) in the same
process without any shared global state.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from mediaq import metrics
from mediaq.api.routes import admin, chaos, health, jobs, stream, uploads
from mediaq.api.routes import metrics as metrics_route
from mediaq.config import Settings, get_settings
from mediaq.db.engine import get_session_factory
from mediaq.errors import (
    AuthError,
    JobNotFoundError,
    MediaQError,
    QueueError,
    QueueFullError,
    StorageError,
)
from mediaq.logging import configure_logging, get_logger
from mediaq.queue.client import QueueClient
from mediaq.redis_client import create_redis_client
from mediaq.storage.object_store import ObjectStore

logger = get_logger(__name__)

METRICS_ROLE = "api"

# Built dashboard assets (dashboard/dist after `npm run build`, Phase 6),
# served as static files so the whole project is one deployable unit —
# no separate static-hosting story needed for a portfolio demo.
DASHBOARD_DIST_DIR = Path(__file__).resolve().parents[3] / "dashboard" / "dist"

_ERROR_STATUS_CODES: dict[type[Exception], int] = {
    AuthError: 401,
    JobNotFoundError: 404,
    QueueFullError: 429,
    QueueError: 400,
    StorageError: 502,
    MediaQError: 500,
}


def _status_for(exc: Exception) -> int:
    for exc_type, code in _ERROR_STATUS_CODES.items():
        if isinstance(exc, exc_type):
            return code
    return 500


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings
    configure_logging()
    metrics.init_multiprocess_dir(settings, METRICS_ROLE)

    redis = create_redis_client(settings)
    app.state.queue_client = QueueClient(redis, settings)
    app.state.object_store = ObjectStore(settings)
    app.state.object_store.ensure_bucket()
    app.state.session_factory = get_session_factory(settings)

    logger.info("api_started", chaos_endpoint_enabled=settings.enable_chaos_endpoint)
    yield
    redis.close()
    logger.info("api_stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="mediaq", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings or get_settings()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # portfolio demo: dashboard dev server on a different port
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(MediaQError)
    async def _handle_mediaq_error(request: Request, exc: MediaQError) -> JSONResponse:
        return JSONResponse(status_code=_status_for(exc), content={"detail": str(exc)})

    app.include_router(health.router)
    app.include_router(uploads.router)
    app.include_router(jobs.router)
    app.include_router(admin.router)
    app.include_router(stream.router)
    app.include_router(metrics_route.router)

    if app.state.settings.enable_chaos_endpoint:
        app.include_router(chaos.router)

    if DASHBOARD_DIST_DIR.is_dir():
        app.mount("/", StaticFiles(directory=str(DASHBOARD_DIST_DIR), html=True), name="dashboard")

    return app


app = create_app()
