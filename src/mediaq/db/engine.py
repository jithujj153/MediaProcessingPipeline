"""Per-process SQLAlchemy engine.

The engine (and the connection pool it owns) must be created *after* a
worker process starts, never before — a socket opened in a parent process
and inherited by a forked/spawned child is either shared in ways that
corrupt both processes' queries, or simply invalid once the child has its
own event loop / GIL state. `get_engine()` is cached with a plain module
global guarded by the current process id, so each process builds exactly
one engine of its own the first time it needs one, and a stale
parent-process engine can never leak into a child. This is the fix for one
of the "Correctness gaps" in the plan: workers created via
`worker/supervisor.py` (Phase 4) call `get_engine()` for the first time
inside the child process, never inheriting the supervisor's own engine.
"""

from __future__ import annotations

import os

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from mediaq.config import Settings, get_settings

_engine: Engine | None = None
_engine_pid: int | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine(settings: Settings | None = None) -> Engine:
    global _engine, _engine_pid, _session_factory
    current_pid = os.getpid()

    if _engine is None or _engine_pid != current_pid:
        settings = settings or get_settings()
        _engine = create_engine(
            settings.database_url, pool_pre_ping=True, pool_size=5, max_overflow=10
        )
        _session_factory = sessionmaker(bind=_engine, expire_on_commit=False)
        _engine_pid = current_pid

    return _engine


def get_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    get_engine(settings)  # ensures _session_factory is built for this process
    assert _session_factory is not None
    return _session_factory
