"""Prometheus metrics, wired correctly for multiprocess mode.

The classic trap: `prometheus_client`'s default `Counter`/`Histogram`
objects live in in-memory registries. That's fine for a single-process
API, but the worker pool (`worker/supervisor.py`) is N *independent* OS
processes, each importing this module and getting its own private copy
of every metric — scrape any one of them and you see only that one
worker's counters, not the fleet's. `prometheus_client` solves this with
"multiprocess mode": when the `PROMETHEUS_MULTIPROC_DIR` environment
variable is set *before* this module is first imported, every
`Counter`/`Histogram`/`Summary` transparently writes its updates to a
memory-mapped file per (metric, process id) in that directory instead of
holding state in memory, and a `MultiProcessCollector` reads all of them
back and sums across processes at scrape time.

Three things the docs bury and are easy to get wrong, all handled here:

1. `Gauge` doesn't have one obvious way to combine values across
   processes — "current queue depth" should mean "the one true depth
   right now", not "the sum/max/min across every process that happened
   to look at it". This module's Gauges are only ever written from a
   single call site (`refresh_state_gauges`, invoked once per scrape from
   the API process, which is the sole owner of "current state" queries
   against Redis) — that sidesteps the ambiguity entirely rather than
   picking a `multiprocess_mode` and hoping it's the right one.
2. Dead processes' `.db` files must be explicitly cleaned up
   (`multiprocess.mark_process_dead`) or the multiprocess collector keeps
   reporting a crashed worker's last-known counters forever — the
   supervisor calls `mark_process_dead` right after it notices a child
   died, since it's the one process that actually observes that (see
   worker/supervisor.py).
3. The `PROMETHEUS_MULTIPROC_DIR` directory must exist, with the env var
   already pointing at it, *before this module's own import* — see
   config.py's bootstrap for why that ordering constraint pushed the
   directory setup there instead of here.
"""

from __future__ import annotations

import os
from pathlib import Path

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from prometheus_client import multiprocess as prom_multiprocess

from mediaq.config import Settings

# --- Metric definitions -----------------------------------------------
# Counters and Histograms are automatically multiprocess-safe once
# PROMETHEUS_MULTIPROC_DIR is set (see module docstring) — no special
# handling needed here beyond defining them once at import time.

JOBS_CLAIMED = Counter(
    "mediaq_jobs_claimed_total",
    "Jobs successfully claimed from a tier queue",
    ["tier", "job_type"],
)

JOB_DURATION_SECONDS = Histogram(
    "mediaq_job_duration_seconds",
    "Wall-clock time from claim to a terminal per-attempt outcome (ack/retry/dead-letter)",
    ["job_type", "outcome"],
)

JOB_RETRIES = Counter(
    "mediaq_job_retries_total",
    "Attempts that ended in retry_scheduled (will be re-claimed after backoff)",
    ["job_type"],
)

JOB_DEAD_LETTERED = Counter(
    "mediaq_job_dead_lettered_total",
    "Attempts that ended in the job being moved to the dead-letter queue",
    ["job_type"],
)

REAPER_RECOVERIES = Counter(
    "mediaq_reaper_recoveries_total",
    "Jobs the reaper found past their visibility deadline, by outcome",
    ["outcome"],
)

WORKER_RESTARTS = Counter(
    "mediaq_worker_restarts_total",
    "Times the supervisor respawned a worker child that died unexpectedly",
)

# --- State gauges --------------------------------------------------
# Deliberately refreshed from a single call site right before a scrape
# (see refresh_state_gauges) rather than incremented/decremented from
# scattered call sites — see point 1 in the module docstring.

QUEUE_DEPTH = Gauge(
    "mediaq_queue_depth",
    "Current number of queued (not yet claimed) jobs, per tier",
    ["tier"],
    multiprocess_mode="max",
)
INFLIGHT_JOBS = Gauge(
    "mediaq_inflight_jobs",
    "Jobs currently claimed and being processed",
    multiprocess_mode="max",
)
DELAYED_JOBS = Gauge(
    "mediaq_delayed_jobs",
    "Jobs waiting out a backoff delay before their next attempt",
    multiprocess_mode="max",
)
DLQ_SIZE = Gauge(
    "mediaq_dlq_size",
    "Jobs currently sitting in the dead-letter queue",
    multiprocess_mode="max",
)
LIVE_WORKERS = Gauge(
    "mediaq_live_workers",
    "Worker processes with a heartbeat inside the liveness window",
    multiprocess_mode="max",
)


def _metrics_dir(settings: Settings) -> Path:
    """The one multiprocess directory for this container/process tree.
    Every process in the same container (the worker supervisor and every
    child it spawns, or the API's single process) shares it — that's the
    entire point of multiprocess mode. Different containers
    (api/worker/housekeeper) get different filesystems in docker-compose,
    so there's no cross-container collision to worry about; bare local
    runs of more than one role from the same working directory would
    share a directory too, which is a known, accepted limitation of the
    portfolio-demo setup rather than something worth adding directory-
    juggling complexity to avoid (see the eager-file-open note in
    config.py for why "just point each role at its own subdirectory,
    lazily" doesn't actually work).

    `settings.prometheus_multiproc_dir` and the literal
    `PROMETHEUS_MULTIPROC_DIR` env var are guaranteed to agree — see
    config.py, where the field's default is derived from the env var
    (not the other way around) specifically so the two can never drift
    apart the way they briefly did during development here (API
    scraping as empty because the field's own hardcoded default disagreed
    with what docker-compose had already pointed prometheus_client's
    Counters at).
    """
    return Path(settings.prometheus_multiproc_dir)


def init_multiprocess_dir(settings: Settings, role: str) -> Path:
    """Call once, near the very top of a top-level process entrypoint's
    main() (API lifespan startup, worker supervisor's main(),
    housekeeper's main()) — mostly a no-op in Docker, where the
    directory was already created by config.py's import-time bootstrap
    and the env var was already set by the container itself. `role` is
    accepted for parity with `mark_process_dead`/`render_latest` and
    shows up in logs, but does not change *which* directory is used —
    see `_metrics_dir`.

    Deliberately does not delete existing files: on a bare-metal restart
    (not inside an ephemeral container) some of those files may still be
    open by processes that are still alive, and `shutil.rmtree`-ing out
    from under an open mmap is exactly the kind of thing this function
    exists to avoid, not cause.
    """
    path = _metrics_dir(settings)
    path.mkdir(parents=True, exist_ok=True)
    os.environ["PROMETHEUS_MULTIPROC_DIR"] = str(path)
    return path


def mark_process_dead(pid: int, settings: Settings, role: str) -> None:
    """Clean up a dead process's metric files so the MultiProcessCollector
    stops reporting its last-known values forever. Call this from the
    supervisor right after it notices a worker child died, before
    respawning — the one place in this codebase that actually observes a
    worker process die. `role` is unused (see `_metrics_dir`) but kept in
    the signature so call sites read the same way as `init_multiprocess_dir`.
    """
    del role
    prom_multiprocess.mark_process_dead(pid, path=str(_metrics_dir(settings)))


def build_registry(settings: Settings, role: str) -> CollectorRegistry:
    """A fresh CollectorRegistry wired to read every process's metric
    files back and merge them — must be built anew per scrape (it is not
    a singleton) because MultiProcessCollector snapshots the directory's
    contents at construction time."""
    del role
    registry = CollectorRegistry()
    prom_multiprocess.MultiProcessCollector(registry, path=str(_metrics_dir(settings)))
    return registry


def render_latest(settings: Settings, role: str) -> tuple[bytes, str]:
    registry = build_registry(settings, role)
    return generate_latest(registry), CONTENT_TYPE_LATEST


def refresh_state_gauges(
    queue_depths: dict[str, int],
    inflight_count: int,
    delayed_count: int,
    dlq_length: int,
    live_worker_count: int,
) -> None:
    """Pull-based gauge update: called once per /metrics scrape from the
    API process (the only process that already computes a
    `QueueAdmin.system_snapshot()` for the dashboard), rather than having
    every worker independently push increments/decrements that would
    need reconciling across processes."""
    for tier, depth in queue_depths.items():
        QUEUE_DEPTH.labels(tier=tier).set(depth)
    INFLIGHT_JOBS.set(inflight_count)
    DELAYED_JOBS.set(delayed_count)
    DLQ_SIZE.set(dlq_length)
    LIVE_WORKERS.set(live_worker_count)
