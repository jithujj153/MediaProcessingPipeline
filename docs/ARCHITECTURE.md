# Architecture

This document describes every moving part of `mediaq`, how they fit together, and — for the
Redis layer specifically — the exact on-disk (in-Redis) data structures involved. For *why*
each choice was made instead of an obvious alternative, see
[`DESIGN_DECISIONS.md`](DESIGN_DECISIONS.md). For a file-by-file build-order walkthrough, see
[`LEARNING_PATH.md`](LEARNING_PATH.md).

## System diagram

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
        DEL[delayed ZSET<br/>score = ready_at]
        INF[inflight:deadlines ZSET<br/>score = deadline]
        DLQ[dead letter list]
        HASH[job:id hashes<br/>claim_token, attempt]
    end
    subgraph pool [Worker Supervisor]
        W1[child 1]
        W2[child 2]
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
    API -->|"1. insert pending_enqueue"| PG
    API -->|"2. enqueue.lua"| QC
    API -->|"3. mark queued"| PG
    QC --> W1
    QS --> W2
    QB --> WN
    W1 -->|claim.lua| INF
    W1 --> MinIO
    W1 --> PG
    W1 -->|"nack.lua: retry"| DEL
    W1 -->|"nack.lua: exhausted"| DLQ
    DP -->|promote_delayed.lua| QS
    RP -->|reap.lua| INF
    RC --> PG
    API -->|SSE stats| Dash
```

## Components

### Redis — the live queue state

Redis holds everything that describes "what work exists right now and who's doing it". Nothing
here is ever read from worker-local memory or clocks — see [Clock](#clock) below.

| Structure | Type | Purpose |
|---|---|---|
| `mediaq:q:{tier}` | List | One list per tier (`critical`/`standard`/`bulk`); `RPOP`/`LPUSH` |
| `mediaq:q:wake` | List | Doorbell — enqueue pushes a token here so a parked worker's `BLPOP` wakes instantly |
| `mediaq:job:{job_id}` | Hash | The job envelope, flattened into fields (never one JSON blob) so `HSET status=... claim_token=...` can update individual fields atomically |
| `mediaq:inflight:deadlines` | Sorted set | member=`job_id`, score=visibility deadline (epoch ms) — the reaper's entire input |
| `mediaq:delayed` | Sorted set | member=`job_id`, score=`ready_at` (epoch ms) — jobs waiting out backoff |
| `mediaq:dlq` | List | Job IDs that exhausted `max_attempts` |
| `mediaq:wrr:cursor` | String (counter) | Monotonic `INCR` driving weighted round-robin tier selection |
| `mediaq:workers:{worker_id}` | String, TTL | Short-TTL heartbeat key; a worker "is alive" iff this key hasn't expired |

All key construction lives in one place: [`src/mediaq/queue/keys.py`](../src/mediaq/queue/keys.py).

### Queue scripts — every state transition is one atomic Lua script

| Script | Does |
|---|---|
| `enqueue.lua` | `HSETNX` job hash (idempotent), `LPUSH` onto the tier queue, `LPUSH` a wake token |
| `claim.lua` | Weighted round-robin tier selection via the WRR cursor, `RPOP`, `ZADD inflight:deadlines`, `HSET` a fresh claim token, returns the envelope |
| `ack.lua` | Guarded by claim-token match; on success, removes from in-flight and marks `completed` |
| `nack.lua` | Guarded by claim-token match; either reschedules into `delayed` (with a backoff-computed `ready_at`) or dead-letters if `attempt >= max_attempts` |
| `heartbeat.lua` | `ZADD ... XX GT` — extends the deadline only if the job is still in-flight and only if the new deadline is later than the current one |
| `promote_delayed.lua` | Moves jobs whose `ready_at` has passed from `delayed` back onto their tier queue, pushes a wake token |
| `reap.lua` | Finds in-flight jobs past their deadline, treats each exactly like `nack.lua` would (reschedule or dead-letter) |

Scripts are cached by SHA (`EVALSHA`) with automatic `NOSCRIPT` reload — see
[`queue/scripts.py`](../src/mediaq/queue/scripts.py). Every script takes `now` as an explicit
argument computed from Redis `TIME`, not from any caller's local clock (see [Clock](#clock)).

### Claim lifecycle

One atomic Lua call does all of this:

1. Weighted round-robin tier selection via the WRR cursor (default weights: critical 3 /
   standard 2 / bulk 1 per cycle) with a credit counter so heavy critical load still lets bulk
   through eventually — it is *never* fully starved.
2. Non-blocking `RPOP` from the selected tier's queue.
3. `ZADD inflight:deadlines {now + visibility_timeout} {job_id}`.
4. `HSET job:{id} state=processing claim_token={new_token} worker_id=... attempt=N+1`.
5. Return the full envelope to the caller.

If every tier was empty, [`QueueClient.claim()`](../src/mediaq/queue/client.py) parks the
worker on `BLPOP mediaq:q:wake` (with a bounded timeout) instead of retrying in a tight loop,
then tries once more. This gets sub-millisecond wakeup latency *and* real weighted priority —
something a single `BLMOVE` cannot do (see `claim_simple()` in the same file, kept specifically
as a side-by-side contrast for [`LEARNING_PATH.md`](LEARNING_PATH.md)).

### Fencing tokens — closing the reaper/zombie race

Every successful `claim.lua` call mints a fresh `claim_token` into the job hash. `ack.lua`,
`nack.lua`, and `heartbeat.lua` all refuse to act unless the caller's token still matches the
one currently stored. When the reaper reaps a job (its worker presumed crashed), the job gets a
new token on its next claim — so if the original ("zombie") worker was actually still alive and
finishes late, its `ack` is rejected cleanly by token mismatch rather than silently
double-processing or corrupting state. Backed up by deterministic derivative object keys
(`derived/{job_id}/{variant}.jpg`, see [`storage/keys.py`](../src/mediaq/storage/keys.py)), so a
genuine reprocess overwrites rather than duplicates output.

### Clock

Every deadline (`inflight:deadlines` scores, `delayed` scores, heartbeat expiry checks) is
computed from Redis's own `TIME` command — see [`clock.py`](../src/mediaq/clock.py) — never from
`time.time()` on a worker, API, or housekeeper process. Clock skew between processes (real on
any multi-host deployment) would otherwise silently corrupt both the reaper's "is this job
overdue" check and the delayed set's "is it time to retry yet" check.

### Backoff

`delay = min(base * 2^attempt, cap)`, then full jitter: `random.uniform(0, delay)`. Defaults
`base=2s`, `cap=300s`, `max_attempts=5`. Pure function in
[`queue/backoff.py`](../src/mediaq/queue/backoff.py), property-tested with Hypothesis for
monotonicity, boundedness, and non-negativity — see
[`tests/unit/test_backoff.py`](../tests/unit/test_backoff.py).

### Postgres — the durable record

Redis is the source of truth for "what should happen right now"; Postgres is the source of
truth for "what happened, ever" — it survives a Redis `FLUSHALL`, supports SQL queries for the
dashboard, and hosts the outbox-lite `pending_enqueue` state.

- `users(id, tier, created_at)` — `tier` decides which Redis priority queue a user's jobs land in.
- `jobs(id, user_id, tier, job_type, payload_json, status, attempt_count, max_attempts, last_error, trace_id, ...)`
  — `id` matches the Redis `job_id` exactly; `payload_json` is persisted so the reconciler can
  reconstruct a Redis job hash from scratch if a row never made it into Redis.
- `media_files(id, job_id, storage_key, file_type, variant, width, height, size_bytes, ...)` —
  one row per stored object (the original plus each derivative).

See [`db/models.py`](../src/mediaq/db/models.py). Migrations are managed with Alembic
(`src/mediaq/db/migrations/`).

### Outbox-lite: closing the dual-write gap

Inserting a Postgres row and pushing to Redis is not one transaction. The sequence is:

1. Insert the `jobs` row with `status=pending_enqueue`, commit.
2. Push the job into Redis via `enqueue.lua` (idempotent — `HSETNX` on `job_id`).
3. Update the row to `status=queued`, commit.

If the process crashes between steps 1 and 2, the row is stranded in `pending_enqueue`. The
**reconciler** ([`services/reconciler.py`](../src/mediaq/services/reconciler.py)) sweeps rows
stuck there past a grace period and re-enqueues them — safe to call repeatedly because of the
`HSETNX` idempotency.

### MinIO / object storage

`storage/object_store.py` wraps boto3 against MinIO's S3-compatible API: presigned `PUT` for
direct-from-browser uploads (the correct default — proxying large files through the API is not),
presigned `GET` for downloads, and deterministic derivative keys so reprocessing overwrites
rather than duplicates. `storage/keys.py` centralises the key scheme, mirroring `queue/keys.py`'s
philosophy for Redis.

### Worker pool

`worker/supervisor.py` spawns `N` independent, long-lived child processes — deliberately not
`multiprocessing.Pool`, which would force a single parent to serialize every `claim()` call and
destroy the "each worker owns its own in-flight job" model heartbeat/reap depend on. The start
method is chosen explicitly (`forkserver` on Linux, `spawn` on Windows — see
`resolve_start_method()`), never left to the interpreter's platform-dependent default. Dead
children are respawned; `SIGTERM`/`SIGINT` trigger a graceful drain (finish or nack the current
job, then exit) via a shared `multiprocessing.Event`, bounded by `DRAIN_TIMEOUT_SECONDS`.

Each child (`worker/child.py`) runs its own `claim → download → process → upload → persist →
ack` loop against its own per-process Redis connection, SQLAlchemy engine, and S3 client — all
constructed *inside* the child, never inherited from the parent (a pre-fork engine would hand
every child a corrupted socket). A background thread sends periodic heartbeats
(`worker/heartbeat.py`) so long-running jobs extend their own visibility deadline instead of
being falsely reaped.

### Housekeeper services

Three independent long-running loops, each doing one job:

- **`delayed_poller.py`** — calls `promote_delayed()` on a ~1s cadence, moving backed-off jobs
  back onto their tier queue once `ready_at` has passed.
- **`reaper.py`** — calls `reap_expired()` on a loop, recovering jobs from workers that stopped
  heartbeating (crashed, killed, hung).
- **`reconciler.py`** — sweeps `pending_enqueue` rows stuck past a grace period back into Redis.

### Media processing

`processing/registry.py` maps a `job_type` to a handler function — the seam for adding new job
types (e.g. a future `transcode` handler backed by ffmpeg) without touching the worker loop
itself. `processing/images.py` implements the `thumbnail`/`resize` handlers with Pillow: EXIF
orientation correction, a decompression-bomb guard (rejecting a claimed pixel count before
decoding, not after), and format normalization.

### API

FastAPI app factory + lifespan (`api/app.py`) constructs every process-level resource (Redis
connection, SQLAlchemy engine, S3 client) exactly once, after process start, and stores it on
`app.state` — never at import time. Routes:

| Route group | Purpose |
|---|---|
| `uploads` | Presigned-PUT upload flow, plus a direct-proxy upload for demos/benchmarks |
| `jobs` | Job status lookup, ownership-checked against the caller's API key |
| `admin` | Queue/DLQ snapshot, DLQ replay |
| `stream` | Server-Sent Events stream of live queue-depth/worker stats for the dashboard |
| `metrics` | Unauthenticated Prometheus scrape endpoint |
| `chaos` | Env-gated (`MEDIAQ_ENABLE_CHAOS_ENDPOINT`) endpoint that forces one in-flight job to look reaper-expired, for demoing recovery without OS-level process access |
| `health` | Liveness/readiness |

`api/auth.py` maps an API key to a `(user_id, tier)` pair — tier is never client-supplied,
closing the "anyone can self-assign `critical`" gap.

### Dashboard

Vite + React + TypeScript + Tailwind, built to static assets and served directly by the FastAPI
app (`StaticFiles` mount) — one deployable unit, no separate static hosting. Live queue-depth
chart (via SSE), job table, drag-and-drop upload with a tier selector, a DLQ inspector with
one-click replay, a worker panel showing heartbeat ages, and a "kill a worker" button that hits
the chaos endpoint to visibly demonstrate recovery.

### Observability

`metrics.py` wires `prometheus_client` for multiprocess mode correctly:
`PROMETHEUS_MULTIPROC_DIR` is set and the directory created before any metric object is
constructed anywhere in the process tree (metrics silently report only one process's numbers
otherwise), and `MultiProcessCollector` aggregates across all worker children plus the API
process. Full metric set: queue depth per tier, claim latency, job duration histogram by type,
retry counts, DLQ size, in-flight gauge, reaper recoveries, worker restarts. Prometheus scrapes
`/metrics`; a Grafana dashboard is provisioned from JSON checked into
[`docker/grafana/provisioning`](../docker/grafana/provisioning).

Structured logging (`logging.py`, via `structlog`) emits JSON with trace-id correlation, so a
single `trace_id` can be grepped across the API, every worker, and the housekeeper.

## Data flow: one job, end to end

1. Client `POST /uploads/proxy` (or presigned PUT direct to MinIO, then `POST /uploads/notify`).
2. API inserts a `jobs` row as `pending_enqueue`, commits.
3. API calls `enqueue.lua` — job hash created, pushed onto its tier's list, wake token pushed.
4. API updates the row to `queued`, commits.
5. An idle worker (parked on `BLPOP` or already polling) calls `claim.lua`, gets the envelope,
   heartbeat thread starts.
6. Worker downloads the original from MinIO, runs the registered handler for `job_type`,
   uploads derivative(s) to deterministic keys, writes `media_files` rows.
7. Worker calls `ack.lua` (claim token still valid) → job marked `completed` in Redis and
   Postgres, removed from `inflight:deadlines`.
8. On failure: `nack.lua` either reschedules into `delayed` (backoff-computed `ready_at`) or, if
   `attempt >= max_attempts`, pushes onto the DLQ.
9. If the worker crashes at any point after step 5 without acking, the reaper's next tick finds
   the job past its deadline in `inflight:deadlines` and repeats step 8's logic on its behalf —
   with a fresh claim token minted for whoever claims it next, fencing off the dead worker.
