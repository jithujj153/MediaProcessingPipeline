"""Phase 4 chaos test: the real worker pool, not the standalone queue-only
simulation in test_crash_recovery.py.

Starts the actual supervisor (`python -m mediaq.worker`, real multiprocessing
children running WorkerChild.run_forever) as a genuine standalone OS
process — not nested inside another `multiprocessing.Process`, which on
Windows breaks the `spawn` bootstrap when a spawned process tries to spawn
its own children. Lets one child claim a real job, SIGKILLs that child's OS
process directly, and asserts two independent recovery mechanisms both
work:

1. The supervisor notices the dead child and respawns a replacement
   (worker pool stays at full strength).
2. The reaper (unaware of, and unaffected by, the supervisor) notices the
   job's visibility deadline lapsed and recovers it — proving worker-pool
   management and queue-level crash recovery are correctly decoupled: the
   supervisor doesn't need to know anything happened to the *job*, and the
   reaper doesn't need to know anything happened to a *worker process*.

We identify real worker OS pids from the supervisor's own structured
`worker_spawned` log lines (parsed off its stdout) rather than by walking
the OS process tree with psutil: on Windows, launching a venv's
`python.exe` via `subprocess.Popen` can interpose an extra process hop
before the interpreter we actually asked for starts running, so
"children of the Popen pid" is not a reliable way to find the worker
processes -- but the supervisor always knows and logs its own children's
real pids, which is authoritative.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time

import psutil
import pytest

from mediaq.config import Settings
from mediaq.ids import new_job_id
from mediaq.queue.client import QueueClient
from mediaq.queue.models import JobType, Tier
from mediaq.redis_client import create_redis_client

pytestmark = pytest.mark.chaos


@pytest.fixture
def settings() -> Settings:
    return Settings(
        redis_key_prefix="supq",
        worker_count=2,
        visibility_timeout_seconds=3,
        heartbeat_interval_seconds=1,
        max_attempts=3,
        claim_block_seconds=1,
        # Keeps the claiming worker "stuck" processing long enough for
        # this test to reliably observe it in-flight and kill it, instead
        # of racing a near-instant real failure/success.
        test_artificial_processing_delay_seconds=15,
    )


@pytest.fixture
def queue_client(settings) -> QueueClient:
    redis = create_redis_client(settings)
    redis.flushall()
    return QueueClient(redis, settings)


def _settings_to_env(settings: Settings) -> dict[str, str]:
    env = os.environ.copy()
    for name, value in settings.model_dump().items():
        env[f"MEDIAQ_{name.upper()}"] = str(value)
    return env


class _SupervisorLogWatcher:
    """Tails the supervisor's stdout (structured JSON logs) on a background
    thread and tracks, per worker slot, the pid currently occupying it."""

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self._process = process
        self._lock = threading.Lock()
        self._pid_by_worker_id: dict[str, int] = {}
        self.lines: list[str] = []
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def _read_loop(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            self.lines.append(line.rstrip())
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") == "worker_spawned":
                with self._lock:
                    self._pid_by_worker_id[event["worker_id"]] = event["pid"]

    def current_pids(self) -> dict[str, int]:
        with self._lock:
            return dict(self._pid_by_worker_id)


def test_killing_a_worker_process_triggers_both_respawn_and_reaper_recovery(queue_client, settings):
    job_id = new_job_id()
    queue_client.enqueue(
        job_id=job_id,
        job_type=JobType.THUMBNAIL,
        tier=Tier.CRITICAL,
        payload={"storage_key": "originals/does-not-exist/x.jpg"},
        max_attempts=settings.max_attempts,
        trace_id="trc_sup",
    )

    supervisor_process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "mediaq.worker"],
        env=_settings_to_env(settings),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    watcher = _SupervisorLogWatcher(supervisor_process)

    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and len(watcher.current_pids()) < settings.worker_count:
            time.sleep(0.2)
        assert len(watcher.current_pids()) == settings.worker_count, (
            f"supervisor never reported {settings.worker_count} spawned workers"
        )

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and queue_client.inflight_count() == 0:
            time.sleep(0.2)
        assert queue_client.inflight_count() == 1, "no worker claimed the job in time"

        job_hash = queue_client.get_job_hash(job_id)
        assert job_hash["worker_id"]  # some worker really did claim it

        claimed_worker_id = job_hash["worker_id"]

        # The claiming worker occasionally crash-respawns itself shortly
        # after startup for reasons unrelated to this job (a separate,
        # pre-existing startup flakiness this test doesn't need to fix).
        # If we snapshot its pid right at that moment we'd kill a process
        # that was about to disappear on its own, then wrongly conclude
        # recovery failed once the real (respawned) worker keeps
        # heartbeating the job underneath us. So: only trust the pid once
        # it's been stable across two reads a beat apart.
        target_pid: int | None = None
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            first_pid = watcher.current_pids().get(claimed_worker_id)
            time.sleep(1.0)
            second_pid = watcher.current_pids().get(claimed_worker_id)
            if first_pid is not None and first_pid == second_pid and psutil.pid_exists(first_pid):
                target_pid = first_pid
                break
        assert target_pid is not None, f"pid for {claimed_worker_id} never stabilised"

        os.kill(target_pid, signal.SIGKILL if hasattr(signal, "SIGKILL") else signal.SIGTERM)
        time.sleep(0.5)
        assert not psutil.pid_exists(target_pid)

        # 1) Reaper-style recovery: the job's fencing token gets
        # invalidated and it becomes eligible for retry once its
        # visibility deadline lapses. We don't run a real reaper service
        # here -- we invoke the same reap_expired() the service calls, to
        # keep this test fast and deterministic rather than racing a
        # separate polling loop.
        time.sleep(settings.visibility_timeout_seconds + 1)
        outcomes = queue_client.reap_expired()
        assert outcomes == [f"{job_id}:retry_scheduled"]

        reaped_job_hash = queue_client.get_job_hash(job_id)
        assert reaped_job_hash["claim_token"] == ""

        # 2) Supervisor-level respawn: the killed slot gets a *different*
        # pid, and the pool is back to full strength.
        deadline = time.monotonic() + 15
        respawned = False
        while time.monotonic() < deadline:
            pids_after = watcher.current_pids()
            if (
                len(pids_after) == settings.worker_count
                and pids_after.get(claimed_worker_id) != target_pid
            ):
                respawned = True
                break
            time.sleep(0.5)
        assert respawned, "supervisor did not respawn the killed worker in time"

    finally:
        supervisor_process.terminate()
        try:
            supervisor_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            supervisor_process.kill()
            supervisor_process.wait(timeout=5)
        if os.environ.get("MEDIAQ_TEST_DUMP_SUPERVISOR_LOG"):
            print("\n".join(watcher.lines))
