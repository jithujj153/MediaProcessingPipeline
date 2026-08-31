# mediaq

A production-grade media processing pipeline built on a **from-scratch Redis priority job
queue** — atomic Lua claims, fencing tokens, heartbeat-based crash recovery, exponential
backoff with full jitter, and dead-lettering — wrapped in a FastAPI upload/status service, a
multiprocessing worker pool, MinIO object storage, Postgres persistence, and a live React
dashboard.

It exists to answer one question concretely, not just claim it on a resume: **if a worker is
`SIGKILL`ed mid-job, does the system recover the job exactly once, with no duplicate output and
no lost work?** [`tests/chaos/test_crash_recovery.py`](tests/chaos/test_crash_recovery.py) answers
that in CI, every run.

## Why this exists

Off-the-shelf queues (Celery, RQ, SQS) solve this problem well, and in a real production system
you should generally reach for one of them — see [`docs/WHY_NOT_CELERY.md`](docs/WHY_NOT_CELERY.md)
for the honest version of that tradeoff. This project builds the queue itself because the
*mechanics* of atomic claiming, fencing, and crash recovery are exactly the part a framework
hides from you, and they are the part worth being able to explain from first principles.

## Architecture at a glance

```mermaid
flowchart TB
    subgraph clients [Clients]
        Dash[React Dashboard]
        CLI[mediaq CLI]
    end
    API[FastAPI Upload/Status API]
    PG[(Postgres<br/>jobs, media_files, users)]
    MinIO[(MinIO<br/>originals + derivatives)]
    subgraph redis [Redis]
        QC[q:critical]
        QS[q:standard]
        QB[q:bulk]
        DEL[delayed ZSET]
        INF[inflight:deadlines ZSET]
        DLQ[dead letter list]
    end
    subgraph pool [Worker Supervisor]
        W1[child 1]
        WN[child N]
    end
    subgraph house [Housekeeper]
        DP[delayed poller]
        RP[reaper]
        RC[reconciler]
    end
    Dash --> API
    CLI --> API
    API -->|presigned PUT| MinIO
    API -->|enqueue.lua| QC
    API -->|persist| PG
    QC --> W1
    QB --> WN
    W1 -->|claim.lua| INF
    W1 --> MinIO
    W1 --> PG
    W1 -->|nack.lua: retry| DEL
    W1 -->|nack.lua: exhausted| DLQ
    DP -->|promote_delayed.lua| QS
    RP -->|reap.lua| INF
    RC --> PG
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full breakdown of every component,
[`docs/DESIGN_DECISIONS.md`](docs/DESIGN_DECISIONS.md) for the reasoning behind the non-obvious
choices, and [`docs/LEARNING_PATH.md`](docs/LEARNING_PATH.md) for a file-by-file walkthrough of the
codebase in the order it was actually built.

## Highlights

- **Atomic everything.** Every multi-step state transition (`enqueue`, `claim`, `ack`, `nack`,
  `heartbeat`, `promote_delayed`, `reap`) is a single Lua script — no operation can be observed
  half-done.
- **Weighted priority, no starvation.** `claim.lua` walks `critical`/`standard`/`bulk` in a
  credit-based weighted round-robin so `bulk` jobs are never starved outright, but `critical`
  gets proportionally more claims under load.
- **Fencing tokens close the reaper/zombie race.** A reaped job gets a fresh claim token; the
  original (zombie) worker's late `ack` is rejected by token mismatch, not just by a soft "check
  if already done" heuristic that has a real race window.
- **Crash-safe by construction, not by luck.** Redis `TIME` is the single clock for all
  deadlines (never worker-local clocks), Redis runs with `appendonly yes`, and outbox-lite
  writes make a crash between "insert row" and "push to Redis" self-healing via the reconciler.
- **Real multiprocessing, not `Pool`.** The worker supervisor spawns N independent long-lived
  children, each running its own claim → process → ack loop, with an explicit start method
  (`forkserver` on Linux, `spawn` on Windows) and graceful SIGTERM draining.
- **Multiprocess-safe Prometheus metrics**, a provisioned Grafana dashboard, structured JSON
  logs with trace-id correlation, and a live React dashboard with a "kill a worker" chaos button
  that visibly demonstrates recovery.

## Quickstart

```bash
git clone <this repo> && cd job_queue-scheduler
cp .env.example .env
docker compose up -d --build
docker compose exec api alembic -c src/mediaq/db/alembic.ini upgrade head
```

Then open:

- **Dashboard:** http://localhost:5173
- **API docs (OpenAPI):** http://localhost:8000/docs
- **MinIO console:** http://localhost:9001 (`mediaq` / `mediaq123456`)
- **Grafana:** http://localhost:3000 (anonymous viewer access)
- **Prometheus:** http://localhost:9090

Demo API keys are pre-seeded in `.env.example` (`demo-free-key` → standard tier,
`demo-premium-key` → critical tier, `demo-bulk-key` → bulk tier). Upload a file from the
dashboard or:

```bash
curl -X POST http://localhost:8000/uploads/proxy \
  -H "X-API-Key: demo-premium-key" \
  -F "job_type=thumbnail" \
  -F "file=@some_image.jpg"
```

Full local dev, testing, and troubleshooting instructions live in
[`docs/RUNBOOK.md`](docs/RUNBOOK.md).

## Running the tests

```bash
pip install -e ".[dev]"
pytest -q -m "not integration and not chaos"   # unit tests, no docker needed
docker compose up -d redis postgres minio minio-init
alembic -c src/mediaq/db/alembic.ini upgrade head
pytest -q -m integration                        # against the real stack
pytest -q -m chaos -s                           # SIGKILLs a real worker, asserts recovery
```

Windows users: `.\make.ps1 test-unit` / `test-integration` / `test-chaos` wrap the same commands.

## Repository layout

```
├─ src/mediaq/
│  ├─ config.py logging.py clock.py ids.py errors.py metrics.py   # cross-cutting
│  ├─ queue/       keys.py models.py backoff.py scripts.py client.py dlq.py admin.py
│  │  └─ scripts/  enqueue.lua claim.lua ack.lua nack.lua heartbeat.lua
│  │                promote_delayed.lua reap.lua
│  ├─ db/          engine.py models.py repository.py     migrations/ (alembic)
│  ├─ storage/     object_store.py keys.py                          # MinIO / S3
│  ├─ processing/  registry.py images.py result.py                  # media handlers
│  ├─ worker/      supervisor.py child.py heartbeat.py
│  ├─ services/    delayed_poller.py reaper.py reconciler.py        # housekeeper
│  ├─ api/         app.py deps.py auth.py schemas.py routes/
│  └─ cli.py
├─ dashboard/      Vite + React + TS + Tailwind, SSE live updates
├─ bench/          load.py scenarios.py report.py                   # throughput/latency numbers
├─ tests/          unit/  integration/ (real docker stack)  chaos/
├─ docker/         Dockerfiles, redis.conf, prometheus.yml, grafana provisioning
└─ docs/           ARCHITECTURE.md DESIGN_DECISIONS.md WHY_NOT_CELERY.md
                    RUNBOOK.md BENCHMARKS.md LEARNING_PATH.md
```

## Documentation index

| Document | What it covers |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Every component, the data flow, and Redis key layout |
| [`docs/DESIGN_DECISIONS.md`](docs/DESIGN_DECISIONS.md) | Why each non-obvious choice was made, and the deferred-work seams |
| [`docs/WHY_NOT_CELERY.md`](docs/WHY_NOT_CELERY.md) | The honest tradeoff of building this instead of using an off-the-shelf queue |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Local dev, deployment, operational runbook, troubleshooting |
| [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) | Measured throughput and p50/p95/p99 latency by tier |
| [`docs/LEARNING_PATH.md`](docs/LEARNING_PATH.md) | Every file, in build order, with why-now/gotchas/verify-it |

## License

MIT — see [`LICENSE`](LICENSE).
