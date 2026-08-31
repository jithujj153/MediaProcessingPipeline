"""`mediaq` — the operator/demo CLI.

Everything here calls the exact same objects the API and services use
(`QueueClient`, `DlqInspector`, `QueueAdmin`, `ObjectStore`) — there is no
parallel "CLI version" of any queue logic, so `mediaq snapshot` and
`GET /admin/snapshot` can never drift apart.
"""

from __future__ import annotations

import json
import sys

import typer
import uvicorn

from mediaq.config import get_settings
from mediaq.db.engine import get_session_factory
from mediaq.db.repository import JobRepository, UserRepository
from mediaq.ids import new_job_id, new_trace_id
from mediaq.logging import configure_logging
from mediaq.queue.admin import QueueAdmin
from mediaq.queue.client import QueueClient
from mediaq.queue.dlq import DlqInspector
from mediaq.queue.models import JobType, Tier
from mediaq.redis_client import create_redis_client

app = typer.Typer(help="mediaq: operate and demo the media processing pipeline")


def _queue_client() -> QueueClient:
    settings = get_settings()
    return QueueClient(create_redis_client(settings), settings)


@app.command()
def enqueue(
    storage_key: str = typer.Argument(
        ..., help="Object storage key of an already-uploaded original"
    ),
    job_type: JobType = typer.Option(JobType.THUMBNAIL, "--type"),
    tier: Tier = typer.Option(Tier.STANDARD, "--tier"),
    user_id: str = typer.Option("cli-user", "--user-id"),
) -> None:
    """Enqueue a job directly, bypassing the HTTP upload flow — for
    demoing/exercising the queue against a file already sitting in
    MinIO. Still goes through the full outbox-lite sequence, mirroring
    exactly what api/routes/uploads.py does."""
    settings = get_settings()
    queue_client = _queue_client()
    session_factory = get_session_factory(settings)

    job_id = new_job_id()
    trace_id = new_trace_id()
    payload = {"storage_key": storage_key}

    with session_factory() as session:
        UserRepository(session).get_or_create(user_id, tier=tier.value)
        JobRepository(session).create_pending(
            job_id=job_id,
            user_id=user_id,
            tier=tier.value,
            job_type=job_type.value,
            payload=payload,
            max_attempts=settings.max_attempts,
            trace_id=trace_id,
        )
        session.commit()

        queue_client.enqueue(
            job_id=job_id,
            job_type=job_type,
            tier=tier,
            payload=payload,
            max_attempts=settings.max_attempts,
            trace_id=trace_id,
        )
        JobRepository(session).mark_queued(job_id)
        session.commit()

    typer.echo(job_id)


@app.command()
def snapshot() -> None:
    """Print queue depths, in-flight/delayed/DLQ counts as JSON."""
    admin = QueueAdmin(_queue_client())
    typer.echo(json.dumps(admin.system_snapshot(), indent=2))


@app.command()
def job(job_id: str) -> None:
    """Print a job's raw Redis hash as JSON."""
    admin = QueueAdmin(_queue_client())
    detail = admin.job_detail(job_id)
    if detail is None:
        typer.echo(f"job {job_id} not found", err=True)
        raise typer.Exit(1)
    typer.echo(detail.model_dump_json(indent=2))


dlq_app = typer.Typer(help="Inspect and replay the dead-letter queue")
app.add_typer(dlq_app, name="dlq")


@dlq_app.command("list")
def dlq_list(limit: int = 50) -> None:
    inspector = DlqInspector(_queue_client())
    entries = inspector.list_entries(limit=limit)
    typer.echo(json.dumps([e.model_dump() for e in entries], indent=2, default=str))


@dlq_app.command("replay")
def dlq_replay(job_id: str) -> None:
    inspector = DlqInspector(_queue_client())
    outcome = inspector.replay(job_id)
    typer.echo(outcome)
    if outcome != "replayed":
        raise typer.Exit(1)


@dlq_app.command("replay-all")
def dlq_replay_all(limit: int = 1000) -> None:
    inspector = DlqInspector(_queue_client())
    outcomes = inspector.replay_all(limit=limit)
    typer.echo(json.dumps(outcomes, indent=2))


@app.command()
def serve(
    host: str | None = typer.Option(None),
    port: int | None = typer.Option(None),
    reload: bool = typer.Option(False),
) -> None:
    """Run the API with uvicorn (equivalent to docker/api.Dockerfile's
    entrypoint) — a convenience for local development."""
    settings = get_settings()
    uvicorn.run(
        "mediaq.api.app:app",
        host=host or settings.api_host,
        port=port or settings.api_port,
        reload=reload,
    )


@app.command()
def worker() -> None:
    """Run the worker supervisor in the foreground — equivalent to
    `python -m mediaq.worker`."""
    from mediaq.worker.supervisor import main as supervisor_main

    supervisor_main()


@app.command()
def services() -> None:
    """Run the housekeeper services (delayed poller, reaper, reconciler)
    in the foreground — equivalent to `python -m mediaq.services`."""
    from mediaq.services.__main__ import main as services_main

    services_main()


def main() -> None:
    configure_logging()
    app()


if __name__ == "__main__":
    sys.exit(main())
