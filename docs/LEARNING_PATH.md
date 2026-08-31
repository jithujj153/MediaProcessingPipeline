# Learning path

This document is written last so it describes real code, but it is structured
as if you were writing the project yourself from an empty folder. Read it
top to bottom and you will understand not just *what* each file does, but
*why it had to exist at that moment* — which is what makes the ordering a
reason rather than a list.

Companion docs:

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — how the finished system fits together
- [`DESIGN_DECISIONS.md`](DESIGN_DECISIONS.md) — why each non-obvious choice
- [`WHY_NOT_CELERY.md`](WHY_NOT_CELERY.md) — the honest "should I have just used Celery" answer
- [`RUNBOOK.md`](RUNBOOK.md) — how to run, test, and operate it

---

## Fast path

If you only read **12 files**, read these, in this order. They are the
intellectual core; everything else is wrapping.

| # | File | Why this one |
|---|---|---|
| 1 | [`queue/keys.py`](../src/mediaq/queue/keys.py) | Every Redis key in one place. The data model of the queue, as names. |
| 2 | [`queue/models.py`](../src/mediaq/queue/models.py) | Versioned `JobEnvelope` — the one payload shape the whole system agrees on. |
| 3 | [`queue/scripts/enqueue.lua`](../src/mediaq/queue/scripts/enqueue.lua) | First atomic transition: hash + list + wake doorbell, idempotent on `job_id`. |
| 4 | [`queue/scripts/claim.lua`](../src/mediaq/queue/scripts/claim.lua) | Weighted round-robin, in-flight ZSET, fencing token — all one `EVAL`. |
| 5 | [`queue/client.py`](../src/mediaq/queue/client.py) | `claim()` vs `claim_simple()` side by side: why `BLMOVE` cannot do priority. |
| 6 | [`queue/backoff.py`](../src/mediaq/queue/backoff.py) | Exponential + **full** jitter, as a pure function so Hypothesis can prove it. |
| 7 | [`queue/scripts/ack.lua`](../src/mediaq/queue/scripts/ack.lua) | Fencing-token guard: a zombie's late ack is `fenced`, not honoured. |
| 8 | [`queue/scripts/reap.lua`](../src/mediaq/queue/scripts/reap.lua) | Crash recovery: expire the token, retry or dead-letter, atomically. |
| 9 | [`services/reaper.py`](../src/mediaq/services/reaper.py) | The loop that actually calls `reap.lua`. The project's thesis, as a service. |
| 10 | [`worker/child.py`](../src/mediaq/worker/child.py) | Claim → process → ack, heartbeat thread, SIGTERM drain, fencing-aware. |
| 11 | [`worker/supervisor.py`](../src/mediaq/worker/supervisor.py) | Why not `Pool`; explicit start method; respawn; graceful drain. |
| 12 | [`tests/chaos/test_crash_recovery.py`](../tests/chaos/test_crash_recovery.py) | The resume bullet, executable: `SIGKILL` a worker, assert exact-once recovery. |

---

## Dependency graph

Files that are **truly sequential** (you cannot write B without A) versus
those that can be written in parallel once their prerequisites exist.

```
Phase 0  config.py ──┬── logging.py
                     ├── clock.py
                     ├── ids.py
                     └── errors.py
                              │
Phase 1                       ▼
                     keys.py ── models.py ── enqueue.lua ── claim.lua
                                          └── scripts.py ── client.py
                                                              │
Phase 2                                                       ▼
                     backoff.py ── ack.lua / nack.lua / heartbeat.lua
                                ── promote_delayed.lua / reap.lua
                                ── dlq.py / admin.py
                                ── reaper.py / delayed_poller.py
                                                              │
Phase 3  (parallel with 4 once queue exists)                  ▼
                     db/models.py ── repository.py ── reconciler.py
                     db/engine.py
                     storage/keys.py ── object_store.py
                                                              │
Phase 4                                                       ▼
                     processing/registry.py ── images.py
                     worker/heartbeat.py ── child.py ── supervisor.py
                                                              │
Phase 5–8  (wrapping)                                         ▼
                     api/* ── dashboard/* ── metrics.py ── bench/* ── CI
```

Phases 1–2 never touch media, HTTP, or a database. That is deliberate:
the queue is provably correct before any domain code exists.

---

## Stage 0 — Foundation

Nothing here is a queue yet. These files exist so every later file can
import typed config, structured logs, a single clock, and a shared error
hierarchy instead of inventing them ad hoc.

**Checkpoint:** `docker compose up -d redis postgres minio` → all three
healthy; `python -c "from mediaq.config import Settings; print(Settings())"`
prints defaults.

### `pyproject.toml` — packaging, pins, and tool config

- **Why now:** without a package, later files cannot be imported as
  `mediaq.queue.client`. Without pinned deps, "works on my machine" is a lie.
- **What's inside:** `requires-python = ">=3.13"`, exact pins for redis-py /
  FastAPI / SQLAlchemy / Pillow / etc., a `dev` extra for pytest + fakeredis
  + Hypothesis + ruff, `[tool.setuptools.package-data]` so the `.lua` files
  ship inside the wheel (otherwise `pip install .` produces a package that
  fails the first time any Lua-backed call runs).
- **Gotcha:** source-tree test runs never surface a missing package-data
  entry. The `mediaq.queue = ["scripts/*.lua"]` line exists because that
  gap is invisible until someone installs the wheel.
- **Verify it:** `pip install -e ".[dev]"` then `python -c "import mediaq; print(mediaq.__file__)"`.

### `.env.example` / `.gitignore` / `docker-compose.yml` / `docker/redis.conf`

- **Why now:** the queue's crash-safety claim is false if Redis restarts
  with default (in-memory, no AOF) settings. Durability has to be configured
  *before* you start claiming "crash-safe".
- **What's inside:** `appendonly yes` / `appendfsync everysec` — the honesty
  is the ~1s durability window, documented rather than pretended to be zero.
  Compose wires Redis, Postgres, MinIO, plus (later) api/worker/housekeeper.
- **Interview angle:** "Your queue is crash-safe — against what, exactly?"
  Answer: worker crashes, yes. Redis itself losing the last second of AOF,
  no, and we say so.
- **Verify it:** `docker compose up -d redis && docker compose exec redis redis-cli CONFIG GET appendonly` → `yes`.

### `src/mediaq/config.py` — every tunable, typed, in one place

- **Why now:** later files will need timeouts, weights, URLs. Reading
  `os.environ` from those files would scatter "what can be tuned" across
  the codebase. This file is also the earliest import of every entrypoint,
  which is why it bootstraps `PROMETHEUS_MULTIPROC_DIR` before
  `prometheus_client` is ever imported (see Stage 7).
- **What's inside:** `pydantic-settings` `BaseSettings` with `MEDIAQ_`
  prefix. Properties: `tiers`, `tier_weights`, `api_keys`. Cached singleton
  via `get_settings()`.
- **Gotcha:** `PROMETHEUS_MULTIPROC_DIR` must exist *and* be set on
  `os.environ` before any `Counter()`/`Histogram()` construction. This file
  does that with `setdefault` so Docker's already-set value is left alone.
- **Verify it:** `python -c "from mediaq.config import Settings; s=Settings(_env_file=None); print(s.tier_weights)"`.

### `src/mediaq/logging.py` — structured JSON logs with bound context

- **Why now:** once eight worker processes interleave stdout, unstructured
  logs are unreadable. `structlog` lets you `logger.bind(job_id=...,
  trace_id=...)` and grep one job across every process.
- **What's inside:** `configure_logging()` — JSON renderer when
  `log_json=true`, console renderer otherwise. `get_logger(name)`.
- **Verify it:** `MEDIAQ_LOG_JSON=true python -c "from mediaq.logging import configure_logging, get_logger; configure_logging(); get_logger('t').info('hello', job_id='x')"`.

### `src/mediaq/clock.py` — Redis `TIME` as the single clock

- **Why now:** every later deadline (visibility, backoff `ready_at`) is a
  number that must mean the same thing to every process. Worker-local
  `time.time()` plus ordinary container clock skew silently corrupts the
  reaper *and* the delayed set.
- **What's inside:** `now_ms(redis)` → `int(seconds)*1000 + microseconds//1000`
  from `redis.time()`.
- **Concepts:** single source of time; why distributed systems pick one
  clock rather than averaging many.
- **Interview angle:** "Why not `time.time()`?" Because a 2-second skew
  between the worker and the reaper either reaps a healthy job or never
  reaps a dead one, and you will not notice until production.
- **Verify it:** with Redis up, `python -c "from mediaq.clock import now_ms; from mediaq.redis_client import create_redis_client; from mediaq.config import Settings; print(now_ms(create_redis_client(Settings())))"`.

### `src/mediaq/ids.py` — UUIDv7 job/trace IDs, UUIDv4 claim tokens

- **Why now:** enqueue needs a `job_id` and a `trace_id` before anything
  else exists. Claim tokens are minted later but live here so there is one
  ID factory.
- **What's inside:** `uuid7()` (time-ordered — sorts as a string, better
  SCAN/index locality than v4), `new_job_id()`, `new_trace_id()`,
  `new_claim_token()` (v4 hex — no ordering needed, just uniqueness).
- **Verify it:** `python -c "from mediaq.ids import new_job_id; print(new_job_id())"` → `job_<uuid7>`.

### `src/mediaq/errors.py` — one exception hierarchy

- **Why now:** the API (Stage 5) translates any queue/db/storage error into
  an HTTP status from a single mapping. That only works if every error
  shares a base class.
- **What's inside:** `MediaQError` → `QueueError` / `ProcessingError` /
  `StorageError` / `AuthError`. Notable: `FencingTokenMismatchError` (a
  *correctness signal*, not a bug — stop touching the job) and
  `UnsafeMediaError` (never retry).
- **Interview angle:** when is an exception a control-flow signal rather
  than a failure? Fencing is the answer.

### `src/mediaq/redis_client.py` — one connection factory

- **Why now:** `decode_responses=True` must be consistent. Mixing `bytes`
  and `str` across modules is a classic `TypeError` that only shows up
  once real data flows.
- **What's inside:** `create_redis_client(settings) → Redis.from_url(...,
  decode_responses=True)`.
- **Verify it:** with Redis up, `python -c "from mediaq.redis_client import create_redis_client; from mediaq.config import Settings; print(create_redis_client(Settings()).ping())"`.

---

## Stage 1 — Queue core

The queue, with no reliability story yet. After this stage you can
enqueue and claim with real weighted priority. You cannot yet ack, retry,
or recover a crashed worker.

**Checkpoint:** `pytest -q tests/unit/test_keys.py tests/unit/test_models.py tests/unit/test_queue_client.py` → all green. Bulk never starves.

### `src/mediaq/queue/keys.py` — every Redis key, constructed in one place

- **Why now:** you cannot write Lua that names keys, or a client that
  passes them, until the names exist. Scattering `f"mediaq:q:{tier}"`
  literals is how a typo silently creates a second, empty queue.
- **What's inside:** frozen `QueueKeys(prefix)` with methods for
  `queue(tier)`, `wake()`, `job(id)`, `inflight_deadlines()`, `delayed()`,
  `dlq()`, `wrr_cursor()`, `worker_heartbeat(id)`.
- **Concepts:** namespaced key design; the wake list as a *doorbell*, not
  a work queue.
- **Interview angle:** "Show me every piece of state this system stores in
  Redis." This file *is* that answer.
- **Verify it:** `pytest -q tests/unit/test_keys.py`.

### `src/mediaq/queue/models.py` — versioned `JobEnvelope`

- **Why now:** enqueue has to write *something* into the job hash. Without
  a schema (and a `schema_version` from day one), a later field addition
  turns "small change" into "drain the queue first".
- **What's inside:** `Tier`, `JobStatus`, `JobType` (including
  `TRANSCODE` as a reserved seam), `JobEnvelope` with `to_hash_fields` /
  `from_hash` (flattened strings — Redis hashes are `str→str`, and
  individual fields like `claim_token` must be `HSET`able without a
  read-modify-write of a JSON blob), `ClaimedJob` (what `claim()` returns).
- **Gotcha:** storing the envelope as one JSON string looks simpler and
  makes `claim_token` updates a race.
- **Interview angle:** why flatten instead of `HSET payload <json>`?
- **Verify it:** `pytest -q tests/unit/test_models.py`.

### `src/mediaq/queue/scripts/enqueue.lua` — first atomic transition

- **Why now:** a Python `HSET` then `LPUSH` can crash between the two and
  leave a hash with no queue entry (or the reverse). Lua makes both one
  command.
- **What's inside:**
  1. `EXISTS` the job hash — if present, return `0` (idempotent).
  2. `HSET` every envelope field, `attempt=0`, empty `claim_token`.
  3. `LPUSH` `job_id` onto the tier list.
  4. `LPUSH` + `LTRIM 0 0` a wake token (doorbell stays length 1).
- **Concepts:** `EVAL` atomicity; idempotency via existence check (the
  outbox-lite reconciler in Stage 3 depends on this).
- **Interview angle:** why `LTRIM` the wake list to 1? Workers only need
  "something changed", never a count of doorbells.
- **Verify it:** covered by `test_enqueue_creates_hash_and_queue_entry`.

### `src/mediaq/queue/scripts/claim.lua` — the most important script so far

- **Why now:** `BLMOVE` blocks on *one* key. Weighted priority across
  three tiers cannot be expressed by any sequence of independent blocking
  calls. Selection has to happen server-side, atomically.
- **What's inside (line by line):**
  1. Read `n` weights, `INCR` the WRR cursor, `pos = cursor % total_weight`.
  2. Walk the weight prefixes to pick `primary_index` (e.g. weights 3/2/1
     produce the cycle `[c,c,c,s,s,b]`).
  3. `RPOP` that tier; if empty, fall back through every other tier in
     strict priority so a dry high-weight slot never wastes a claim.
  4. If still empty, return `nil`.
  5. `ZADD inflight:deadlines {now+visibility} {job_id}`.
  6. `HINCRBY attempt 1`, `HSET status=processing claim_token=... worker_id=...`.
  7. Return `{job_id, job_type, tier, payload, attempt, max_attempts,
     claim_token, trace_id, schema_version}`.
- **Concepts:** server-side atomicity; weighted round-robin with a
  monotonic cursor (identical whether 1 or 100 workers call it);
  fencing-token mint; why timestamps live in a ZSET (a list cannot carry
  a score).
- **Gotcha:** the job hash key is built by string concat
  (`job_key_prefix .. job_id`) because the id is only known after the
  pop. That is the one spot that would need a hash tag for Redis Cluster.
- **Interview angle:** "Why not three workers, each blocking on one
  tier?" Because then weights become "how many processes you started",
  not a policy, and a quiet critical queue parks a worker that could
  have been draining bulk.
- **Verify it:** `pytest -q tests/unit/test_queue_client.py` — especially
  the fairness test that bulk is claimed under mixed load.

### `src/mediaq/queue/scripts.py` — `EVALSHA` cache + `NOSCRIPT` recovery

- **Why now:** every claim will `EVAL` the same source. Sending the full
  script thousands of times a second is wasteful; `EVALSHA` sends 40 hex
  chars. Redis forgetting the SHA (restart, `SCRIPT FLUSH`, new replica)
  raises `NOSCRIPT` — must recover, not crash.
- **What's inside:** `LuaScript` computes SHA1 of source, `evalsha`s,
  on `NoScriptError` does `SCRIPT LOAD` then retries. `ScriptRegistry`
  loads each `.lua` file once per process.
- **Gotcha:** redis-py's `Script` helper already does this. Building it
  by hand is the point of the project — "the library does this for you"
  is easy to hand-wave past.
- **Interview angle:** what happens to an `EVALSHA`-based system the
  moment Redis restarts?
- **Verify it:** implicit in every fakeredis test; after
  `SCRIPT FLUSH` the next claim still succeeds.

### `src/mediaq/queue/client.py` — the one object producers and workers talk to

- **Why now:** Lua is not an API. Something has to assemble KEYS/ARGV,
  mint tokens, park on the wake list, and parse the claim result.
- **What's inside:**
  - `enqueue()` — depth check (backpressure → `QueueFullError`), then
    `enqueue.lua`. Returns `False` if `job_id` already existed.
  - `try_claim()` — one non-blocking WRR attempt.
  - `claim()` — `try_claim`, on miss `BLPOP` the wake list (bounded,
    `RedisTimeoutError` swallowed — client-side socket timeout can beat
    Redis's own nil by milliseconds), then `try_claim` once more.
  - `claim_simple()` — textbook `BLMOVE` against *one* tier. Deliberately
    kept, not wired into ack/nack. The contrast the learning path needs.
- **Concepts:** doorbell + non-blocking selection vs blocking-on-one-key;
  backpressure as a hard limit, not unbounded growth.
- **Gotcha:** `BLPOP` timeout vs redis-py socket timeout. Treating that
  as a crash would take down the claim loop on a busy host.
- **Interview angle:** walk `claim()` vs `claim_simple()` and explain
  why they cannot be the same function.
- **Verify it:** `pytest -q tests/unit/test_queue_client.py`.

### `tests/conftest.py` / `tests/unit/test_keys.py` / `test_models.py` / `test_queue_client.py`

- **Why now:** a queue you cannot prove is not a queue you can build on.
  fakeredis + lupa gives a real Lua interpreter without a live Redis, so
  WRR/claim are exercised for real, not mocked away.
- **What's inside:** fairness test (bulk is claimed under mixed load),
  concurrent `claim()` from several threads against one fakeredis (no
  double-claim), envelope round-trip.
- **Interview angle:** "How do you test a Lua script without Redis?"
  fakeredis embeds Lua. That is why these are unit tests, not integration.

---

## Stage 2 — Reliability

Ack, nack, heartbeat, delayed retry, reap, DLQ. After this stage a
`SIGKILL`ed worker does not lose its job, and a zombie's late ack does
not double-process it.

**Checkpoint:** `pytest -q -m "not integration" tests/unit/test_backoff.py tests/unit/test_reliability.py` then, with Redis up, `pytest -q -m chaos tests/chaos/test_crash_recovery.py -s`.

### `src/mediaq/queue/backoff.py` — exponential + full jitter, as a pure function

- **Why now:** `nack.lua` needs a `ready_at`. Computing it with only
  `base * 2^attempt` (no jitter) is how a downstream blip becomes a
  synchronized retry stampede.
- **What's inside:** `delay = min(base * 2^(attempt-1), cap)` then
  `random.uniform(0, delay)`. `compute_ready_at_ms`.
  `max_possible_delay_seconds` exists *for tests* to bound the draw.
- **Concepts:** full jitter vs "±10%"; thundering herd; property testing.
- **Interview angle:** why *full* jitter, not decorrelated or equal
  jitter? Because N jobs that failed together must spread across the
  *entire* window, not cluster near the top of it.
- **Verify it:** `pytest -q tests/unit/test_backoff.py` (Hypothesis:
  never negative, never above cap, attempt N's max ≥ attempt N-1's max).

### `src/mediaq/queue/scripts/ack.lua` — complete, or refuse

- **Why now:** a worker that finishes must leave a durable "done" and
  drop out of `inflight:deadlines`. Without a token check, a reaped-and-
  retried job can be marked completed by the *original*, slow worker
  while a second worker is still processing it.
- **What's inside:** `HGET claim_token`; if missing or ≠ ARGV, return
  `fenced`. Else `ZREM` in-flight, `HSET status=completed`.
- **Concepts:** fencing tokens as compare-and-swap for ownership.
- **Interview angle:** "Check if already completed" is not enough —
  walk the window where the reaper requeues a job the original worker
  is still finishing.
- **Verify it:** `tests/unit/test_reliability.py` (zombie ack after
  token change → `False`).

### `src/mediaq/queue/scripts/nack.lua` — retry or dead-letter, atomically

- **Why now:** "remove from in-flight, bump attempt, compute backoff,
  add to delayed" as four Redis commands can crash mid-sequence and
  lose the job. This script is those four steps as one.
- **What's inside:** same token guard; `ZREM` in-flight; if
  `attempt >= max_attempts` → `failed` + `LPUSH` DLQ; else
  `retry_scheduled` + `ZADD delayed ready_at`. Jittered `ready_at`
  comes from Python (`random`) because this path is one job per call.
- **Verify it:** reliability tests — 3 nacks with `max_attempts=3`
  land in the DLQ.

### `src/mediaq/queue/scripts/heartbeat.lua` — extend deadline, never regress it

- **Why now:** a fixed 5-minute visibility timeout falsely reaps any
  legitimately slow job. Heartbeats decouple "how long can one job run"
  from "how fast do we notice a crash".
- **What's inside:** token guard; `ZADD GT XX new_deadline` — `XX` =
  only if the member still exists (a reaped job is already gone, so a
  late heartbeat cannot resurrect it); `GT` = only move the score
  forward, never backward.
- **Gotcha:** omitting `XX` lets a zombie re-insert a job the reaper
  already gave up on.
- **Interview angle:** explain `ZADD GT XX` as if it were the whole
  interview.
- **Verify it:** reliability tests — heartbeat after reap returns
  `fenced` / no-op.

### `src/mediaq/queue/scripts/promote_delayed.lua` — backoff elapsed → back on the tier list

- **Why now:** nack puts jobs in a ZSET scored by `ready_at`. Something
  has to move them back. Redis has no "notify me when the min score
  crosses now" — polling `ZRANGEBYSCORE -inf now` once a second is the
  honest design, not a shortcut.
- **What's inside:** batched `LIMIT`; for each ready id, `ZREM`,
  `LPUSH` onto `queue_prefix .. tier`, then one wake token if anything
  moved.
- **Gotcha:** no `LIMIT` + a post-outage thundering herd of ready jobs
  = one Lua call that blocks every other client.
- **Verify it:** reliability tests — a job with `ready_at` in the past
  is claimed on the next `promote` + `claim`.

### `src/mediaq/queue/scripts/reap.lua` — the project's thesis, in Lua

- **Why now:** a worker that dies cannot ack. Without this script those
  jobs sit in `inflight:deadlines` forever (or until a human notices).
- **What's inside:**
  1. `ZRANGEBYSCORE inflight -inf now LIMIT 0 batch`.
  2. For each: `ZREM`; blank `claim_token` and `worker_id` (this is
     what makes the zombie's later ack harmless).
  3. If attempts exhausted → DLQ; else compute backoff *in Lua*
     (`math.random`) and `ZADD delayed`. Lua jitter here because a
     batch of N jobs as N Python round-trips would defeat the point.
- **Concepts:** visibility timeout; token invalidation as the fence;
  batching so a huge backlog cannot stall Redis.
- **Interview angle:** this is the file. Walk a SIGKILL mid-job
  through these lines.
- **Verify it:** `pytest -q -m chaos tests/chaos/test_crash_recovery.py -s`.

### `src/mediaq/queue/scripts/dead_letter.lua` / `replay_dlq.lua`

- **Why now:** some failures must never retry (decompression bombs).
  Operators must be able to put a fixed job back on the queue without
  a half-done `LREM`/`LPUSH` losing it.
- **What's inside:** `dead_letter.lua` — token guard, skip the attempt
  check, straight to DLQ. `replay_dlq.lua` — `LREM`, reset
  `attempt=0`, `LPUSH` onto the original tier, or `not_found` /
  `job_missing`.
- **Verify it:** DLQ replay tests in `test_reliability.py`.

### `src/mediaq/queue/dlq.py` / `admin.py`

- **Why now:** the dashboard and CLI need "show me the DLQ" and "how
  deep is each tier" without each growing its own Redis calls.
- **What's inside:** `DlqInspector.list_entries` uses `LRANGE` (peek,
  not `LPOP`). `QueueAdmin.system_snapshot()` is the one payload the
  dashboard's stats panel and `/metrics` both read.

### `src/mediaq/services/base.py` — the housekeeper loop, written once

- **Why now:** reaper, delayed poller, and (Stage 3) reconciler are the
  same shape: tick, sleep, stop on SIGTERM. Writing that three times is
  how you get three slightly different signal bugs.
- **What's inside:** `ServiceLoop(name, interval, tick, stop_event=)`.
  If `stop_event` is passed, this class does **not** register signals
  (those only work on the main thread — the housekeeper runs three
  loops as sibling threads). Sleep is sliced at 0.5s so a stop during
  a long idle is noticed promptly.
- **Gotcha:** `signal.signal()` from a non-main thread raises
  `ValueError`. `services/__main__.py` owns signals and hands every
  loop the same `Event`.

### `src/mediaq/services/reaper.py` / `delayed_poller.py`

- **Why now:** Lua does not run itself. These are ~2s / ~1s loops that
  call `reap_expired()` / `promote_delayed()` and increment metrics.
- **Interview angle (reaper):** this loop plus
  `test_crash_recovery.py` is the difference between "a queue that
  loses jobs when a worker dies" and "a queue that doesn't".
- **Verify it:** chaos test (reaper) and reliability promote test
  (poller).

### `tests/unit/test_backoff.py` / `test_reliability.py` / `tests/chaos/test_crash_recovery.py`

- **Why now:** Stage 2's checkpoint *is* these tests. The chaos test
  starts a real OS process (`_hang_worker.py`), `SIGKILL`s it after it
  claims, waits for visibility timeout, asserts the reaper rescheduled,
  asserts the dead process's token is rejected, asserts DLQ after
  exhaustion.
- **Gotcha:** fakeredis cannot simulate a second process dying. Chaos
  tests use a real Redis (testcontainers or the compose stack).
- **Interview angle:** "Prove it." This file is the proof.

---

## Stage 3 — Persistence and storage

Redis is "what should happen right now". Postgres is "what happened,
ever". MinIO holds bytes. The dual-write gap between Postgres and Redis
is closed with outbox-lite, not with a distributed transaction.

**Checkpoint:** `pytest -q -m integration tests/integration/test_repository.py tests/integration/test_reconciler.py tests/integration/test_object_store.py`.

### `src/mediaq/db/engine.py` — one engine per OS process, never inherited

- **Why now:** Stage 4's supervisor will `spawn`/`forkserver` children.
  A SQLAlchemy engine created in the parent hands every child a
  corrupted or shared socket.
- **What's inside:** module globals `_engine` + `_engine_pid`. If
  `os.getpid()` ≠ the pid that built the engine, rebuild.
  `pool_pre_ping=True`.
- **Concepts:** process-boundary resource ownership; why `fork` +
  sockets is a classic footgun.
- **Interview angle:** "Where do you create the engine?" Inside the
  child, the first time it is needed — never before `Process.start()`.
- **Verify it:** implicit in every worker integration test; the
  pid-guard is the testable part.

### `src/mediaq/db/models.py` — `users`, `jobs`, `media_files`

- **Why now:** the API cannot persist an upload, and the reconciler
  cannot reconstruct a never-enqueued job, without a row that holds
  `payload_json`.
- **What's inside:** `JobRowStatus` mirrors the Redis statuses plus
  **`pending_enqueue`** — Postgres-only, the outbox-lite gap state.
  `payload_json` is not decoration: if Redis never saw the job, this
  column is the only thing the reconciler can re-enqueue *with*.
- **Verify it:** Alembic `upgrade head` then `\d jobs` in `psql`.

### `src/mediaq/db/migrations/` + `alembic.ini`

- **Why now:** `create_all` in app startup is how production schemas
  drift. One initial revision (`users` / `jobs` / `media_files` plus
  the status+created_at index the reconciler and dashboard query).
- **Verify it:** `alembic -c src/mediaq/db/alembic.ini upgrade head`.

### `src/mediaq/db/repository.py` — conditional `UPDATE`, never a blind overwrite

- **Why now:** a worker's "completed" and the reconciler's "queued"
  can race on the same row. Last-write-wins would resurrect a finished
  job.
- **What's inside:**
  - `create_pending` — step 1 of outbox-lite, committed *before* Redis.
  - `mark_queued` — `WHERE status = pending_enqueue` only.
  - `sync_status_from_redis` — `WHERE status NOT IN (completed, failed)`.
  - `mark_replayed` — the one write allowed to override `failed`.
  - `list_stuck_pending_enqueue(older_than_seconds)`.
- **Concepts:** compare-and-swap as SQL; terminal states as a latch.
- **Interview angle:** why is `mark_queued` not `UPDATE jobs SET
  status='queued' WHERE id=?`?
- **Verify it:** `tests/integration/test_repository.py`.

### `src/mediaq/storage/keys.py` / `object_store.py`

- **Why now:** workers need to download an original and upload a
  derivative. Deterministic keys (`derived/{job_id}/{variant}.ext`)
  are the other half of idempotency: fencing stops two workers
  *acting* concurrently; these keys make a genuine reprocess overwrite
  instead of duplicating.
- **What's inside:** boto3 against MinIO, presigned PUT/GET, path-style
  addressing, `public_url` for the anonymous-download `derived/` prefix.
- **Gotcha:** proxying large uploads through FastAPI burns the API's
  memory. Presigned PUT is the correct default; `/uploads/proxy` exists
  only for the dashboard demo.
- **Interview angle:** why deterministic keys, not `uuid.jpg`?
- **Verify it:** `tests/integration/test_object_store.py`.

### `src/mediaq/services/reconciler.py` — close the dual-write gap

- **Why now:** insert-row-then-push-to-Redis is not one transaction. A
  crash between them leaves `pending_enqueue` forever unless something
  sweeps it.
- **What's inside:** `reconcile_once` lists rows older than 30s, calls
  `enqueue()` (idempotent), then `sync_status_from_redis` to whatever
  Redis now says (which may already be past `queued`). Factored out of
  the loop so tests can call it synchronously.
- **Concepts:** transactional outbox, lite (no separate outbox table —
  the row *is* the outbox).
- **Interview angle:** walk a crash after `create_pending` commit and
  before `enqueue.lua`.
- **Verify it:** `tests/integration/test_reconciler.py`.

---

## Stage 4 — Workers and real media

The queue is now fed with actual images and drained by real OS processes.

**Checkpoint:** drop a JPEG on `/uploads/proxy`, find a thumbnail in
MinIO; `kill -9` a child and watch the supervisor respawn *and* the
reaper recover the job.

### `src/mediaq/processing/result.py` / `registry.py`

- **Why now:** `worker/child.py` must not `if job_type == thumbnail`.
  The registry is the seam for a future ffmpeg `transcode` handler:
  `@register(JobType.TRANSCODE)` on a new file, nothing else changes.
  `JobType.TRANSCODE` already exists in `models.py` so the seam is
  visible in the type system before it is implemented.
- **What's inside:** `Handler = Callable[[ClaimedJob, bytes],
  list[Derivative]]`. `get_handler` raises `UnsupportedJobTypeError`.
- **Interview angle:** how do you add a new job type without touching
  the worker loop?

### `src/mediaq/processing/images.py` — Pillow, defensively

- **Why now:** a worker with no handler is a claim loop that immediately
  nacks everything.
- **What's inside:** `_open_guarded` reads the header, refuses if
  `width * height > 40_000_000` **before** `.load()`, then
  `ImageOps.exif_transpose`. `handle_thumbnail` (LANCZOS, preserve
  aspect). `handle_resize` (never upscale; if every requested width is
  larger than the original, re-encode at original size so the job still
  produces *something*). JPEG flatten onto white rather than silently
  dropping alpha.
- **Gotchas:** (1) EXIF orientation — phones store sideways + a tag;
  resize-without-transpose bakes the wrong rotation into every
  derivative. (2) Decompression bombs — `Image.open` does not allocate
  pixels; `.load()` does. Check declared size first.
- **Interview angle:** when does `Image.open` allocate, and why does
  that matter for a public upload endpoint?
- **Verify it:** `pytest -q tests/unit/test_images.py`.

### `src/mediaq/worker/heartbeat.py` — a thread, not a process

- **Why now:** `child.py` will hold a job for longer than the
  visibility timeout if the image is large. Something must `ZADD GT XX`
  on a cadence.
- **What's inside:** daemon `Thread`, `Event.wait(interval)` as the
  sleep (interruptible), stops itself if `heartbeat()` returns `False`
  (fenced). Pillow/ffmpeg release the GIL in C, so this I/O-bound
  thread is not fighting the worker for a core.
- **Verify it:** implicit in child tests; unit coverage in
  `test_worker_liveness_and_chaos.py`.

### `src/mediaq/worker/child.py` — the inner loop

- **Why now:** something has to call `claim()` in a loop. That something
  must also survive a bad job without dying, drain on SIGTERM instead
  of abandoning in-flight work, and treat a fenced ack as "discard,
  do not retry".
- **What's inside:**
  1. Construct Redis / engine / S3 **inside** this process.
  2. Loop: touch worker-heartbeat key, `claim()`, `_process_one`.
  3. `_process_one`: start `HeartbeatThread`, download, `get_handler`,
     upload derivatives to deterministic keys, persist `media_files`,
     `ack`. On `UnsafeMediaError` → `dead_letter`. On other
     `ProcessingError` / unexpected → `nack`. On fenced ack → log and
     drop. DB sync failures are logged, never crash the loop (Redis
     already decided).
  4. Stop signal checked once per bounded `claim()`, so shutdown
     finishes the current job first.
- **Concepts:** cooperative drain; isolation of handler failures;
  Redis as source of truth, Postgres as a lagging mirror.
- **Interview angle:** what does this process do when `ack()` returns
  `False`? Nothing to the job. The reaper already reassigned it.
- **Verify it:** `tests/integration/test_worker_child.py`.

### `src/mediaq/worker/supervisor.py` — N children, not a `Pool`

- **Why now:** `Pool` fans out a known task list from a parent. Using
  it here would serialize `claim()` on the parent and destroy
  per-worker in-flight ownership.
- **What's inside:** `resolve_start_method` — `spawn` on Windows,
  `forkserver` elsewhere, never the interpreter default (`fork` is
  deprecated as the POSIX default in 3.13). Shared `Event` for drain
  (`Process.terminate()` on Windows is `TerminateProcess`, not
  SIGTERM). On unexpected death: `mark_process_dead` (Prometheus),
  increment `WORKER_RESTARTS`, respawn. The respawned child is *new*
  — recovering the dead child's job is the reaper's job, not this
  one's. Drain timeout then `kill()`.
- **Concepts:** start methods; orphan vs. reaped work; supervisor
  vs. worker responsibilities.
- **Interview angle:** why is `multiprocessing.Pool` the wrong
  primitive? And why set the start method explicitly?
- **Verify it:** `pytest -q -m chaos tests/chaos/test_supervisor_recovery.py`.

---

## Stage 5 — API

HTTP is now a client of the same `QueueClient` / repositories the CLI
and workers already use. No parallel "API version" of any queue logic.

**Checkpoint:** `docker compose up -d` + `GET /docs` live; `curl` a
proxy upload with `X-API-Key: demo-premium-key` and watch it complete.

### `src/mediaq/api/app.py` — factory + lifespan

- **Why now:** tests need independently-configured apps in one process.
  A module-level `app = FastAPI()` with import-time Redis connections
  makes that impossible and also constructs sockets before the process
  is ready (the same discipline as `db/engine.py`).
- **What's inside:** `create_app(settings=)` stashes settings on
  `app.state`; lifespan builds Redis / `QueueClient` / `ObjectStore` /
  session factory; maps `MediaQError` subclasses to HTTP status
  (`QueueFullError` → 429, `AuthError` → 401, …); mounts
  `dashboard/dist` if present; registers the chaos router only when
  `enable_chaos_endpoint`.
- **Verify it:** `tests/integration/test_api.py::test_health_endpoints`.

### `src/mediaq/api/auth.py` — API key → user → tier

- **Why now:** without this, a client sends `tier=critical` and the
  priority story collapses.
- **What's inside:** `X-API-Key` header, lookup in
  `settings.api_keys`, `AuthenticatedUser(user_id, tier)`. The client
  chooses a key, never a tier.
- **Interview angle:** where does tier come from, and why must that
  not be a request field?
- **Verify it:** API tests — wrong/missing key → 401; premium key
  enqueues `critical`.

### `src/mediaq/api/deps.py` / `schemas.py`

- **Why now:** routes should not reach into `app.state` themselves, and
  request/response shapes belong in one module so OpenAPI stays honest.
- **What's inside:** providers that return the lifespan-built
  `QueueClient` / `ObjectStore` / session. `get_db_session` yields and
  always closes.

### `src/mediaq/api/routes/health.py`

- **Why now:** orchestrators need two different answers. `/health/live`
  is "is the process up" (never touches Redis). `/health/ready` is
  "can it serve" (pings Redis + `SELECT 1`). Restarting the API because
  Redis blipped is how you turn a dependency blip into an outage.
- **Interview angle:** liveness vs readiness — give a concrete failure
  mode for conflating them.

### `src/mediaq/api/routes/uploads.py`

- **Why now:** this is how a job enters the system.
- **What's inside:** both paths run the same outbox-lite sequence
  (`create_pending` → commit → `enqueue.lua` → `mark_queued`).
  `POST /uploads/presign` returns a presigned PUT (bytes never enter
  this process). `POST /uploads/proxy` reads the file and `put_object`s
  it — for the dashboard only. Tier always from `AuthenticatedUser`.
  Presign enqueues *before* the client has uploaded; a worker that
  claims early just fails the download and retries — already a handled
  path, not a special case.
- **Interview angle:** why is the proxy path not the default?

### `src/mediaq/api/routes/jobs.py` / `admin.py` / `stream.py` / `chaos.py`

- **jobs:** Redis first (live attempt/status), Postgres for ownership,
  timestamps, derivatives. Ownership, not tier, gates visibility.
- **admin:** snapshot, recent jobs, DLQ list/replay. Gated by "any
  valid key" (portfolio demo; a real deploy would add `is_admin`).
- **stream:** SSE (`text/event-stream`), `X-Accel-Buffering: no` so
  nginx does not buffer the stream into uselessness. The dashboard
  currently polls `/admin/snapshot` instead — browsers' `EventSource`
  cannot send `X-API-Key`. The endpoint remains for curl / server-side
  clients.
- **chaos:** env-gated. Cannot SIGKILL a worker in another container;
  force-expires one in-flight deadline and calls `reap_expired()` —
  the same Lua path a real kill would hit. Real SIGKILL lives in
  `tests/chaos/`.
- **Gotcha (SSE):** reverse-proxy buffering. Without
  `X-Accel-Buffering: no` and `Cache-Control: no-cache`, "live"
  updates arrive in one lump when the connection closes.

### `src/mediaq/cli.py`

- **Why now:** operators and the learning-path checkpoints need
  `mediaq snapshot` / `mediaq dlq replay` without opening a browser.
  Every command calls the same objects the API uses.
- **Verify it:** `mediaq snapshot` against a running stack.

---

## Stage 6 — Dashboard

The demo you screen-record. Built to static assets; FastAPI can serve
`dashboard/dist` directly so the whole project is one deployable unit.

**Checkpoint:** open http://localhost:5173, paste `demo-premium-key`,
drag a JPEG, watch the depth chart and job table, open the DLQ panel,
click "kill a worker" while a job is in flight and watch recovery.

### `dashboard/` — Vite + React + TS + Tailwind + Recharts

- **Why now:** Stages 1–5 are correct but not *visible*. The chaos
  button is the portfolio moment.
- **What's inside:**
  - `ConnectBar` — API key in memory, not localStorage (demo keys are
    in `.env.example` anyway; still no reason to persist them).
  - `QueueDepthChart` / `StatsCards` — live depths, inflight, delayed, DLQ.
  - `JobTable` — recent jobs from `/admin/jobs`.
  - `UploadPanel` — drag-drop → `/uploads/proxy` (the path that exists
    so this panel does not have to implement presigned PUT twice).
  - `DlqPanel` — list + one-click replay.
  - `WorkerPanel` — heartbeat ages from `live_workers`.
  - `ChaosButton` — `POST /chaos/simulate-worker-crash`.
- **Gotcha:** native `EventSource` cannot set headers, so the dashboard
  polls `/admin/snapshot` on the same 1.5s cadence the SSE stream uses.
  The SSE route is still real.
- **Verify it:** `cd dashboard && npm run build` (CI-equivalent); or
  `docker compose up dashboard` and click through the flows above.

---

## Stage 7 — Observability

A worker pool is N processes. Default Prometheus metrics silently
report one of them.

**Checkpoint:** `GET http://localhost:8000/metrics` shows
`mediaq_queue_depth` / `mediaq_jobs_claimed_total`; Grafana at
`:3000` has the provisioned dashboard.

### `src/mediaq/metrics.py`

- **Why now:** without this, you cannot say "throughput at N workers"
  with a straight face, and you cannot see reaper recoveries except by
  grepping logs.
- **What's inside:** Counters/Histograms for claims, duration, retries,
  DLQ, reaper recoveries, worker restarts. Gauges for depth / inflight /
  delayed / DLQ / live workers, each with `multiprocess_mode="max"` and
  written from **one** call site (`refresh_state_gauges`) on scrape —
  "current depth" is not something you want to *sum* across processes.
  `init_multiprocess_dir`, `mark_process_dead`, `build_registry` (fresh
  `MultiProcessCollector` per scrape — it snapshots the directory at
  construction time).
- **Gotchas:**
  1. `PROMETHEUS_MULTIPROC_DIR` must be set before this module is
     imported. `config.py` does that.
  2. Label-less metrics open their mmap file at `Counter()` construction,
     not first write — the directory must already exist.
  3. Dead processes' `.db` files live forever until
     `mark_process_dead`. The supervisor is the only place that observes
     a child die, so it is the only place that calls this.
- **Interview angle:** "We scrape `/metrics` and the numbers look
  low." Walk multiprocess mode from env var → mmap files → collector
  → dead-file leak.
- **Verify it:** `tests/unit/test_metrics.py`; then hit `/metrics`
  after claiming a job and find `mediaq_jobs_claimed_total`.

### `src/mediaq/metrics_server.py` / `api/routes/metrics.py`

- **Why now:** the worker supervisor has no FastAPI app. It hosts
  `/metrics` on a background `ThreadingHTTPServer` that rebuilds the
  registry per request (`prometheus_client.start_http_server` binds a
  registry once and is wrong for multiprocess). The API's `/metrics`
  is unauthenticated — Prometheus has no API-key concept; isolation is
  network-level (compose), not application-level.
- **Verify it:** `curl localhost:8000/metrics` and
  `curl localhost:9100/metrics` (worker) / `:9200` (housekeeper).

### `docker/prometheus.yml` / `docker/grafana/provisioning/`

- **Why now:** a dashboard that exists only in someone's Grafana
  click-ops is not part of the project. Provisioned JSON in git means
  `docker compose up grafana` shows the real dashboard.
- **Verify it:** http://localhost:3000 → mediaq dashboard.

---

## Stage 8 — Numbers, docs, CI

**Checkpoint:** `ruff check src tests bench` clean; unit + integration
+ chaos green in CI shape; `docs/BENCHMARKS.md` exists from a real run.

### `bench/scenarios.py` / `load.py` / `report.py`

- **Why now:** "critical is faster than bulk" is a claim until you
  measure end-to-end latency (upload sent → job observed `completed`),
  not just POST duration. The harness talks HTTP only — no
  `QueueClient` import — so the numbers match what a real integrator
  sees.
- **What's inside:** ramped concurrency, weighted random tier, tiny
  generated JPEG via `/uploads/proxy`, poll `/jobs/{id}`. `report.py`
  writes the p50/p95/p99 table in `docs/BENCHMARKS.md`.
- **Verify it:** `python -m bench.load --concurrency 2 5 --jobs-per-client 2` then `python -m bench.report bench/results/latest.json`.

### `.github/workflows/ci.yml`

- **Why now:** tests that only run locally rot. CI runs ruff, unit
  tests (no Docker), then the *same* compose services a developer
  starts, then integration + chaos. That is what keeps "works in CI"
  and "works on my machine" from drifting.
- **Verify it:** push a branch; or run the same commands locally from
  the workflow file.

### `README.md` / `docs/ARCHITECTURE.md` / `DESIGN_DECISIONS.md` /
`WHY_NOT_CELERY.md` / `RUNBOOK.md` / this file

- **Why now:** written last so they describe code that exists. The
  deferred seams (Go workers, ffmpeg, cron, cloud deploy) live in
  `DESIGN_DECISIONS.md` so they read as sequenced roadmap, not gaps.
- **Verify it:** you are reading it.

---

## Per-stage checkpoints (runnable)

| Stage | Command | You should see |
|---|---|---|
| 0 | `docker compose up -d redis postgres minio minio-init` | three healthy services, MinIO console on `:9001` |
| 1 | `pytest -q tests/unit/test_queue_client.py` | fairness + no double-claim, no Docker |
| 2 | `pytest -q tests/unit/test_reliability.py tests/unit/test_backoff.py` | fencing, DLQ, Hypothesis |
| 2b | `pytest -q -m chaos tests/chaos/test_crash_recovery.py -s` | SIGKILL → reap → fenced zombie → DLQ |
| 3 | `pytest -q -m integration tests/integration/test_reconciler.py` | stuck `pending_enqueue` is re-enqueued |
| 4 | `pytest -q tests/unit/test_images.py tests/chaos/test_supervisor_recovery.py` | bomb rejected; child respawned |
| 5 | `pytest -q -m integration tests/integration/test_api.py` | health, auth, upload, admin |
| 6 | open `:5173`, upload, click chaos | live chart + visible recovery |
| 7 | `curl -s localhost:8000/metrics \| findstr mediaq_` | labelled counters + gauges |
| 8 | `ruff check src tests bench` and `pytest -q` | the same bar CI runs |

---

## Interview cheat sheet

Questions this codebase is built to answer, mapped to a file:

| Question | File |
|---|---|
| Why can't `BLMOVE` do priority? | `claim.lua` + `claim_simple()` |
| How do you claim atomically across three lists? | `claim.lua` |
| What closes the reaper/zombie race? | `ack.lua` fencing token |
| How do you notice a dead worker without falsely reaping a slow one? | `heartbeat.lua` `ZADD GT XX` |
| What happens if Redis restarts mid-`EVALSHA`? | `scripts.py` `NOSCRIPT` |
| Why Redis `TIME`? | `clock.py` |
| Why not `multiprocessing.Pool`? | `supervisor.py` |
| Why set the start method explicitly? | `supervisor.py` `resolve_start_method` |
| How do you not lose a job if Postgres commits and Redis never sees it? | `reconciler.py` + `enqueue.lua` idempotency |
| Why conditional `UPDATE`? | `repository.py` |
| Why is Prometheus empty for workers 2–N? | `metrics.py` multiprocess mode |
| Prove crash recovery. | `tests/chaos/test_crash_recovery.py` |
| Why not Celery? | `docs/WHY_NOT_CELERY.md` |
