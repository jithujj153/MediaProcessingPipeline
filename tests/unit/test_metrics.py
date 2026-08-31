"""Phase 7: proves the multiprocess metrics wiring actually merges values
written by more than one process, not just that the module imports
cleanly. Uses a real child process (not a thread) because the whole
point of multiprocess mode is that in-memory Counters in one process are
invisible to another — a thread test would pass even with the
multiprocess plumbing entirely missing.
"""

from __future__ import annotations

import multiprocessing as mp
import os

import pytest
from prometheus_client import Gauge

from mediaq import metrics
from mediaq.config import Settings


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    # init_multiprocess_dir() below mutates the *process-wide*
    # PROMETHEUS_MULTIPROC_DIR env var, not just this test's Settings
    # object — every other already-imported Counter/Histogram in this
    # same pytest process (including ones other test modules exercise)
    # reads that same global at first-write time. monkeypatch restores it
    # automatically at teardown so this test can't leave a later test in
    # the same session pointed at a tmp_path that's since been deleted.
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", os.environ["PROMETHEUS_MULTIPROC_DIR"])
    return Settings(_env_file=None, prometheus_multiproc_dir=str(tmp_path / "prom"))


def _increment_in_child(settings: Settings) -> None:
    metrics.JOBS_CLAIMED.labels(tier="critical", job_type="thumbnail").inc()
    # A "livesum" gauge specifically to exercise mark_process_dead's real
    # contract: per prometheus_client, that function only ever cleans up
    # gauge files in a "live" multiprocess mode (livesum/liveall) — a
    # dead process's Counter/Histogram files are deliberately *never*
    # deleted (their values must keep contributing to the cumulative
    # total), and this codebase's own Gauges are all "max" mode with a
    # single writer (see metrics.py), so this ad hoc gauge is what
    # actually proves the cleanup mechanism works rather than asserting
    # something prometheus_client never promised.
    Gauge("test_worker_alive", "test-only", multiprocess_mode="livesum").set(1)


def test_multiprocess_collector_sums_counters_across_processes(settings: Settings):
    metrics.init_multiprocess_dir(settings, "test")

    ctx = mp.get_context("spawn")
    for _ in range(3):
        p = ctx.Process(target=_increment_in_child, args=(settings,))
        p.start()
        p.join(timeout=15)
        assert p.exitcode == 0
        metrics.mark_process_dead(p.pid, settings, "test")  # simulate the supervisor's cleanup

    body, content_type = metrics.render_latest(settings, "test")
    text = body.decode()
    assert "text/plain" in content_type
    # Three independent processes each incremented once: the whole point
    # of the MultiProcessCollector is that this reads back as 3.0, not 1.0
    # or 0.0 (which is what a missing/misconfigured multiprocess setup
    # would silently report instead).
    assert 'mediaq_jobs_claimed_total{job_type="thumbnail",tier="critical"} 3.0' in text


def test_mark_process_dead_removes_a_crashed_processs_files(settings: Settings, tmp_path):
    metrics.init_multiprocess_dir(settings, "test")
    ctx = mp.get_context("spawn")
    p = ctx.Process(target=_increment_in_child, args=(settings,))
    p.start()
    p.join(timeout=15)
    pid = p.pid

    metrics_dir = tmp_path / "prom"
    live_gauge_files_before = list(metrics_dir.glob(f"gauge_livesum_{pid}.db"))
    assert live_gauge_files_before, (
        "expected the child process to have written a livesum gauge file"
    )

    metrics.mark_process_dead(pid, settings, "test")

    assert not list(metrics_dir.glob(f"gauge_livesum_{pid}.db"))
    # Counter files are the opposite case: they must survive a dead
    # process's cleanup, or the fleet-wide total would silently drop by
    # whatever that process had counted before it died.
    assert list(metrics_dir.glob(f"counter_{pid}.db"))
