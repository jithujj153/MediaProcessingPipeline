# Runbook

Local development, testing, deployment, and troubleshooting for `mediaq`.

## Local development

### Prerequisites

- Docker + Docker Compose
- Python 3.13 (for running things outside Docker, e.g. tests, the CLI)
- Node 20+ (only if working on the dashboard directly, `dashboard/`)

### First-time setup

```bash
git clone <this repo> && cd job_queue-scheduler
cp .env.example .env
python -m venv .venv && .venv/Scripts/activate    # or source .venv/bin/activate on Linux/macOS
pip install -e ".[dev]"
docker compose up -d --build
alembic -c src/mediaq/db/alembic.ini upgrade head   # or: make migrate / .\make.ps1 migrate
```

`docker compose up` starts everything: Redis, Postgres, MinIO (+ a one-shot `minio-init` that
creates the bucket), the API, the worker supervisor, the housekeeper (delayed poller + reaper +
reconciler), the built dashboard, Prometheus, and Grafana.

### Everyday commands

Linux/macOS (`Makefile`) or Windows (`make.ps1` — identical subcommands):

| Command | Does |
|---|---|
| `make up` / `.\make.ps1 up` | `docker compose up -d --build` |
| `make down` / `.\make.ps1 down` | `docker compose down` |
| `make logs` / `.\make.ps1 logs` | Tail API/worker/housekeeper logs |
| `make migrate` / `.\make.ps1 migrate` | Apply Alembic migrations |
| `make test-unit` | fakeredis-backed unit tests, no Docker needed |
| `make test-integration` | Tests against the real Redis/Postgres/MinIO stack |
| `make test-chaos` | SIGKILLs a real worker process, asserts recovery |
| `make lint` | `ruff check src tests` |
| `make fmt` | `ruff check --fix` + `ruff format` |
| `make bench` | `python -m bench.load` against a running stack |
| `make dashboard-dev` | Vite dev server with hot reload, proxied to the API |

### Running only the queue (no API/worker containers)

For iterating on `queue/*.lua` or `queue/client.py` without rebuilding containers:

```bash
docker compose up -d redis postgres minio minio-init
alembic -c src/mediaq/db/alembic.ini upgrade head
mediaq worker      # foreground worker supervisor
mediaq services    # foreground housekeeper (delayed poller + reaper + reconciler)
mediaq serve        # foreground API with --reload-friendly uvicorn
```

### Working on the dashboard

```bash
cd dashboard
npm install
npm run dev          # http://localhost:5173, proxies /api to localhost:8000
```

`docker compose`'s `dashboard` service instead builds `npm run build` output and serves it as
static files (see `docker/dashboard.Dockerfile`); the API also serves the same built assets
directly at `/` when `dashboard/dist` exists (see `api/app.py`), so there's a second, simpler
deployment option that doesn't need a separate container at all.

## Testing

Three tiers, matching the pytest markers in `pyproject.toml`:

```bash
pytest -q -m "not integration and not chaos"   # unit: fakeredis, no docker, ~seconds
docker compose up -d redis postgres minio minio-init
alembic -c src/mediaq/db/alembic.ini upgrade head
pytest -q -m integration                        # real Redis/Postgres/MinIO over localhost
pytest -q -m chaos -s                           # SIGKILLs a real worker child; the "-s" shows recovery logs live
```

Integration and chaos tests connect to the project's own `docker compose` stack over
`localhost` (the same URLs `config.py`'s defaults already point at) rather than spinning up
throwaway `testcontainers` — this keeps "works in CI" and "works on my machine" identical,
since CI brings up the exact same compose services (see `.github/workflows/ci.yml`).

## Benchmarking

```bash
python -m bench.load --base-url http://localhost:8000 --out bench/results/latest.json
python -m bench.report bench/results/latest.json --out docs/BENCHMARKS.md
```

`bench/load.py` ramps concurrency through `bench/scenarios.py`'s levels, mixing tiers by
weight, uploading a small generated JPEG via `/uploads/proxy`, and polling `/jobs/{id}` until
each job reaches a terminal state — so the numbers include real queueing time, not just HTTP
response time. See [`BENCHMARKS.md`](BENCHMARKS.md) for the latest measured run.

## Observability

| Tool | URL | Notes |
|---|---|---|
| Grafana | http://localhost:3000 | Anonymous viewer access; provisioned dashboard already loaded |
| Prometheus | http://localhost:9090 | Scrapes `/metrics` on the API and each worker/housekeeper process |
| API docs | http://localhost:8000/docs | Live OpenAPI/Swagger UI |
| Dashboard | http://localhost:5173 | Live queue depth, job table, DLQ inspector, worker panel |

`GET /health/live` never touches a dependency (container orchestrators should restart on this
one). `GET /health/ready` checks Redis and Postgres connectivity — point a load balancer or
`depends_on: condition: service_healthy` at this one instead.

## Operational tasks

### Inspecting the queue

```bash
mediaq snapshot                 # queue depths, in-flight/delayed/DLQ counts, as JSON
mediaq job <job_id>              # a job's raw Redis hash
```

or `GET /admin/snapshot` / `GET /jobs/{id}` over HTTP with a valid `X-API-Key`.

### Inspecting and replaying the dead-letter queue

```bash
mediaq dlq list --limit 50
mediaq dlq replay <job_id>
mediaq dlq replay-all --limit 1000
```

or via the dashboard's DLQ panel (one-click replay), or `GET`/`POST /admin/dlq/...`.

### Demonstrating crash recovery live

With `MEDIAQ_ENABLE_CHAOS_ENDPOINT=true` (the `.env.example` default):

```bash
curl -X POST http://localhost:8000/chaos/simulate-worker-crash -H "X-API-Key: demo-premium-key"
```

This force-expires one real in-flight job's visibility deadline and immediately reaps it —
exercising the exact same `reap.lua` path a real `SIGKILL` would trigger, without the API
needing OS-level access to the worker containers' process tables (they're separate processes by
design). The dashboard's "kill a worker" button calls this same endpoint. For an actual
OS-level `SIGKILL` of a real worker process, see `tests/chaos/test_crash_recovery.py` and
`tests/chaos/test_supervisor_recovery.py`.

### Re-running a stuck `pending_enqueue` row manually

Normally the reconciler (`services/reconciler.py`) handles this automatically, polling every 5
seconds for rows stuck in `pending_enqueue` longer than `STUCK_THRESHOLD_SECONDS` (30s by
default — long enough that a merely-slow request isn't falsely "fixed" mid-flight). No manual
action is needed; if you need to inspect it, `reconcile_once()` in that module can be called
directly and synchronously (that's exactly what `tests/integration/test_reconciler.py` does).

## Deployment

The project ships as five independently deployable units, each with its own Dockerfile under
`docker/`:

| Service | Dockerfile | Notes |
|---|---|---|
| `api` | `docker/api.Dockerfile` | Stateless; scale horizontally behind a load balancer |
| `worker` | `docker/worker.Dockerfile` | Runs the supervisor; scale by increasing `MEDIAQ_WORKER_COUNT` per instance, or running more instances |
| `housekeeper` | `docker/services.Dockerfile` | Delayed poller + reaper + reconciler; safe to run more than one, all logic is idempotent/token-guarded |
| `dashboard` | `docker/dashboard.Dockerfile` | Static assets behind nginx; or skip entirely and let `api` serve `dashboard/dist` directly |
| Redis / Postgres / MinIO | upstream images | In production, use managed equivalents (ElastiCache/Memorystore, RDS/Cloud SQL, S3) — every connection is a `config.py` URL, no code changes needed |

Every container is configured entirely through environment variables (`MEDIAQ_*`, see
`.env.example`) — there is no baked-in `localhost` assumption anywhere in application code.

### Scaling guidance

- **More throughput, same latency profile:** increase `MEDIAQ_WORKER_COUNT` (more claim loops
  per worker container) and/or run more `worker` containers/instances.
- **Queue backing up under load:** check `mediaq snapshot`'s per-tier depths and
  `MEDIAQ_MAX_QUEUE_DEPTH_PER_TIER` (enqueue raises `QueueFullError` → HTTP 429 past this,
  rather than growing the queue unbounded).
- **DLQ growing:** check `mediaq dlq list` for the actual error messages before replaying in
  bulk — replaying a job that will deterministically fail again just re-burns its retry budget.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Metrics look right for one process but not others | `PROMETHEUS_MULTIPROC_DIR` not set consistently, or set after `mediaq.metrics` was already imported | Confirm the env var is set before Python starts (Docker Compose sets it directly; `config.py` sets a local default very early for bare runs) |
| API returns 401 for a request you expect to succeed | API key not present in `MEDIAQ_API_KEYS_JSON` | Add it to `.env`, then `docker compose up -d --force-recreate api` |
| `NOSCRIPT` errors in logs | Redis restarted (or `SCRIPT FLUSH` ran) and evicted cached scripts | Self-healing — `queue/scripts.py` catches `NOSCRIPT` and reloads automatically; a burst of these right after a Redis restart is expected, not a bug |
| Jobs stuck in `pending_enqueue` in Postgres but never appear in Redis | Process crashed between the two writes | Expected transient state; the reconciler recovers it within its grace period — no manual action needed |
| Worker container restarts in a loop | Check `docker compose logs worker` for the actual exception; the supervisor logs `worker_died_respawning` with the exit code before respawning | Fix the underlying handler exception; a single bad job type should not crash a worker (see `processing/registry.py`'s handler isolation) |
| `ruff format --check` fails in CI | Local change wasn't formatted before commit | Run `make fmt` / `.\make.ps1 fmt` before pushing |
