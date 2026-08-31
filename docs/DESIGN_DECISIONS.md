# Design decisions

The reasoning behind every non-obvious choice in this codebase, organized as problem → naive
approach → why it fails → what's actually implemented. Each of these is also intended to read
as an interview talking point.

## Blockers — designs that flat-out do not work if implemented naively

### `BRPOPLPUSH`/`BLMOVE` cannot express weighted priority across queues

**Naive approach:** one Redis list per tier, workers `BLMOVE` on whichever tier they're
assigned, or round-robin `BLMOVE` calls across all three.

**Why it fails:** `BLMOVE` blocks on exactly one source key. Real weighted priority
("check `critical` three times as often as `bulk`") cannot be expressed by any sequence of
independent blocking calls without them racing unpredictably against each other — and `BRPOPLPUSH`
itself is deprecated since Redis 6.2.

**What's implemented:** claiming happens inside `claim.lua`, a Lua script that walks the tiers
in weighted round-robin order using non-blocking `RPOP`, so tier selection is server-side and
atomic. When every tier is empty, the worker parks on `BLPOP` against a lightweight wakeup list
(`q:wake`) that `enqueue.lua` pushes a token to — sub-millisecond wakeup, zero polling, real
priority, all at once. The naive single-queue `claim_simple()` (a bare `BLMOVE`) is kept in the
codebase side-by-side specifically so [`LEARNING_PATH.md`](LEARNING_PATH.md) can show why it
fails before showing the fix.

### A Redis list cannot carry a timestamp, so a list-based reaper cannot work

**Naive approach:** track in-flight jobs in a list; have the reaper walk it checking each job's
age.

**Why it fails:** a list has no per-member metadata. "Which jobs are overdue" would require
either storing the deadline elsewhere (re-introducing a race between the two structures) or
scanning every job hash on every reaper tick.

**What's implemented:** in-flight state lives in one sorted set,
`mediaq:inflight:deadlines`, member=`job_id`, score=deadline in epoch ms. The reaper's entire
input is one `ZRANGEBYSCORE ... -inf {now}` call. Timestamps come from Redis `TIME` inside Lua,
never from worker-local clocks (see [Clock skew](#clock-skew-corrupts-deadlines-silently)
below) — otherwise clock drift between processes silently corrupts both the reaper and the
delayed-retry set.

### Dual-writing Postgres and Redis has no transaction spanning both

**Naive approach:** `INSERT` a row, then push to Redis.

**Why it fails:** a crash between the two leaves the job permanently stranded — accepted by the
API, durably recorded, but never actually queued for a worker to see.

**What's implemented:** outbox-lite. The row is inserted as `pending_enqueue` and committed,
*then* pushed to Redis, *then* flipped to `queued`. A reconciler loop
([`services/reconciler.py`](../src/mediaq/services/reconciler.py)) sweeps rows stuck in
`pending_enqueue` past a grace period and re-enqueues them. Re-enqueue is safe to call
repeatedly because `enqueue.lua` creates the job hash with `HSETNX` — a second push for a
`job_id` that already exists in Redis is a no-op, not a duplicate.

### Multi-step Redis operations aren't atomic on their own

**Naive approach:** "remove from in-flight, increment attempt count, compute backoff, add to
the delayed set" as four separate round-trip commands.

**Why it fails:** a crash mid-sequence duplicates or loses the job — e.g. removed from in-flight
but never added to delayed, so it vanishes entirely.

**What's implemented:** every multi-step state transition is one Lua script —
`enqueue`, `claim`, `ack`, `nack`, `heartbeat`, `promote_delayed`, `reap` — executed atomically
server-side via `EVAL`/`EVALSHA`. This is the single highest-value design decision in the whole
project: it's what makes every other correctness guarantee (fencing, crash recovery, exactly-once
transitions) possible to reason about at all.

### `multiprocessing.Pool` is the wrong primitive for a worker pool

**Naive approach:** `Pool(processes=N)` and hand it jobs as they're claimed.

**Why it fails:** `Pool` exists to fan a *known* task list out from a parent and collect results
back. Using it here would force the parent process to be the one calling `claim()` on behalf of
every worker — serializing the exact operation (dequeue) that most needs concurrency — and would
eliminate the "each worker owns its own in-flight job, tracked by its own claim token" model
that heartbeat and reap depend on.

**What's implemented:** `worker/supervisor.py` spawns `N` independent, long-lived child
processes, each running its own `claim → process → ack` loop directly against Redis
(`worker/child.py`). The multiprocessing start method is chosen explicitly via
`mp.get_context(...)` — `forkserver` on Linux, `spawn` on Windows — rather than left to the
interpreter's default: `fork` is deprecated as Python's implicit default on POSIX starting in
3.13 (3.14 already defaults to `forkserver`), and Windows never had `fork` at all. Choosing
explicitly, and logging the choice, means behaviour can't silently change across a Python
version bump or a Linux-vs-Windows dev machine — which also keeps the whole thing runnable
natively on Windows, not just inside Docker.

### "Check whether this job ID is already completed" is not sufficient idempotency

**Naive approach:** before processing, check the job's status; skip if already `completed`.

**Why it fails:** there is a real window where the reaper requeues a job the *original* worker
is still (slowly) finishing. Both workers can then write a result — the check-then-act gap is a
genuine race, not a hypothetical one, especially under load or GC pauses.

**What's implemented:** fencing tokens. Every `claim.lua` call mints a fresh `claim_token` into
the job hash. `ack.lua` and `heartbeat.lua` both refuse to act unless the caller's token still
matches what's currently stored. A reaped job gets a new token on its next claim, so the zombie
worker's eventual `ack` is rejected cleanly by a hard comparison, not a soft heuristic. Backed up
by deterministic derivative object keys (`derived/{job_id}/{variant}.jpg`) so a legitimate
reprocess overwrites instead of duplicating output.

## Correctness gaps that are easy to miss

### No heartbeats means a fixed timeout falsely reaps slow-but-healthy jobs

A single fixed visibility timeout forces a choice between "reap slow jobs too eagerly" and
"take too long to notice a real crash." Workers instead extend their own deadline every few
seconds via `heartbeat.lua`'s `ZADD ... XX GT` (only if still in-flight, only if the new
deadline is later — never regresses a deadline backwards), gated by the same claim-token check
as `ack`.

### Redis durability has to be configured, not assumed

The whole "crash-safe claim" story is false if Redis itself loses data on restart. `docker/redis.conf`
ships with `appendonly yes` / `appendfsync everysec` — the durability window (up to ~1s of lost
writes on a hard crash) is documented honestly rather than pretending it's zero.

### Graceful shutdown has to stop the claim loop, not just the process

Without explicit `SIGTERM` handling, every deploy would manufacture reaper work: in-flight jobs
abandoned mid-processing, immediately needing recovery. `worker/supervisor.py` and
`worker/child.py` coordinate a drain: stop claiming new work, finish (or explicitly hand back)
the current job, then exit — bounded by `DRAIN_TIMEOUT_SECONDS` before a hard kill.

### Clock skew corrupts deadlines silently

A worker's local clock and Redis's clock can drift, especially across containers/hosts. Every
deadline computation (`clock.py`) reads Redis `TIME` rather than any process's local clock — one
authority for "what time is it" across the whole system.

### Postgres connections don't survive `fork`

A SQLAlchemy engine created before a `fork`/`forkserver`/`spawn` call hands every child a
corrupted or shared socket. `db/engine.py` builds the engine lazily, once per process, inside
the child's own entrypoint — never inherited from the supervisor.

### Prometheus multiprocess mode is opt-in and easy to get silently wrong

`prometheus_client` decides whether multiprocess mode is even possible the moment it's first
imported, based on whether `PROMETHEUS_MULTIPROC_DIR` is already set — and for label-less
metrics, the backing file is opened eagerly at `Counter()`/`Histogram()` construction, not
lazily on first write. Get the ordering wrong and metrics silently report only one process's
numbers, with no error. `config.py` sets and creates this directory as the very first thing that
runs in any entrypoint, before any `mediaq.metrics` import can execute.

## Deferred work — explicit seams, not omissions

Four things were deliberately scoped out of this build so the "intellectual core" (Phases 0–2:
the queue itself, provably correct with no media/HTTP/database code in the way) stayed the
focus. Each has an explicit seam so adding it later is additive:

- **Go worker reimplementation.** `worker/child.py`'s claim/ack/nack contract is entirely a
  Redis Lua-script protocol, not a Python API — a Go process using any Redis client can call
  `EVALSHA` against the exact same scripts and participate in the same pool. No Python-specific
  state crosses that boundary.
- **ffmpeg video transcode.** `processing/registry.py` maps `job_type` to a handler function.
  `JobType.TRANSCODE` already exists in `queue/models.py` as a reserved enum value; adding the
  handler is a new file in `processing/`, not a change to the worker loop, the queue, or the API.
- **Recurring/cron scheduler.** Nothing in the queue assumes jobs are only ever created by an
  HTTP request. A scheduler service would look exactly like `services/delayed_poller.py`: a loop
  that calls `QueueClient.enqueue()` on a schedule instead of in response to an upload.
- **Cloud deployment.** Every service reads its connection info from `config.py`
  (`pydantic-settings`, environment-driven) and constructs its own process-local resources —
  there's no code that assumes `localhost` or a specific container network. Moving to managed
  Redis/Postgres/S3 is a configuration change, not a code change.
