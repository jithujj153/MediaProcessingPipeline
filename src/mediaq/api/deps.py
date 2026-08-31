"""FastAPI dependency providers.

Every per-request resource (Redis-backed queue client, DB session, S3
client) is built here from objects already constructed once in
`app.py`'s lifespan and stashed on `app.state` — never re-created from
scratch per request, and never a bare module-level global either, so
tests can spin up multiple app instances against different settings
without state leaking between them.
"""

from __future__ import annotations

from collections.abc import Generator

from fastapi import Request
from sqlalchemy.orm import Session

from mediaq.config import Settings
from mediaq.queue.admin import QueueAdmin
from mediaq.queue.client import QueueClient
from mediaq.queue.dlq import DlqInspector
from mediaq.storage.object_store import ObjectStore


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_queue_client(request: Request) -> QueueClient:
    return request.app.state.queue_client


def get_object_store(request: Request) -> ObjectStore:
    return request.app.state.object_store


def get_queue_admin(request: Request) -> QueueAdmin:
    return QueueAdmin(request.app.state.queue_client)


def get_dlq_inspector(request: Request) -> DlqInspector:
    return DlqInspector(request.app.state.queue_client)


def get_db_session(request: Request) -> Generator[Session]:
    session_factory = request.app.state.session_factory
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
