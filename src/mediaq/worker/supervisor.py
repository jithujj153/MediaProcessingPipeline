"""The worker supervisor: spawns N independent, long-lived worker
processes and restarts any that die unexpectedly.

Deliberately not `multiprocessing.Pool` — Pool exists to fan a *known*
list of tasks out from a parent and collect results back, which would
force the parent to be the one calling claim() for everyone, serialising
the exact operation that most needs concurrency, and would destroy the
"each worker owns its own in-flight job" model that heartbeat/reap depend
on. Instead: N children, each running its own independent
claim -> process -> ack loop directly against Redis (worker/child.py).

Start method is chosen explicitly, never left to the interpreter's
default: Python 3.13 deprecates plain `fork` as the implicit default on
POSIX (3.14 already defaults to `forkserver`), and Windows never had
`fork` at all — only `spawn`. Picking a default implicitly would mean this
supervisor's behaviour silently changes across Python versions and
platforms; picking it explicitly, and logging the choice, means it doesn't.
"""

from __future__ import annotations

import multiprocessing as mp
import platform
import signal
import time

from mediaq import metrics
from mediaq.config import Settings, get_settings
from mediaq.logging import configure_logging, get_logger
from mediaq.metrics_server import start_metrics_server
from mediaq.worker.child import WorkerChild

logger = get_logger(__name__)

POLL_INTERVAL_SECONDS = 1.0
DRAIN_TIMEOUT_SECONDS = 30
METRICS_ROLE = "worker"


def resolve_start_method(configured: str) -> str:
    if configured != "auto":
        return configured
    return "spawn" if platform.system() == "Windows" else "forkserver"


def _child_entrypoint(worker_id: str, settings: Settings, stop_event) -> None:
    """Runs inside the freshly spawned/forkserver'd child. Every
    process-level resource — Redis connection, SQLAlchemy engine, S3
    client — is constructed from scratch in here, never inherited from the
    supervisor. See db/engine.py's per-process caching for why a
    pre-fork engine would silently corrupt every child that inherited it.
    """
    configure_logging()
    try:
        WorkerChild(worker_id, settings).run_forever(stop_signal=stop_event)
    except Exception:
        logger.exception("worker_child_crashed", worker_id=worker_id)
        raise


class WorkerSupervisor:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.start_method = resolve_start_method(self.settings.worker_start_method)
        self.context = mp.get_context(self.start_method)
        # A shared Event, not OS signals, is what tells children to stop.
        # multiprocessing.Process.terminate() has no graceful equivalent on
        # Windows (it's a hard TerminateProcess call, not a deliverable
        # SIGTERM), so a cross-platform "please finish your current job and
        # exit" needs an IPC primitive that works the same everywhere —
        # this Event, checked once per bounded claim() call in child.py.
        self.stop_event = self.context.Event()
        self.processes: dict[str, mp.process.BaseProcess] = {}
        self._stop_requested = False

    def _handle_signal(self, signum, _frame) -> None:
        logger.info("supervisor_stop_requested", signal=signum)
        self._stop_requested = True

    def _spawn(self, worker_id: str) -> None:
        process = self.context.Process(
            target=_child_entrypoint,
            args=(worker_id, self.settings, self.stop_event),
            name=worker_id,
        )
        process.start()
        self.processes[worker_id] = process
        logger.info(
            "worker_spawned", worker_id=worker_id, pid=process.pid, start_method=self.start_method
        )

    def run_forever(self) -> None:
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

        logger.info(
            "supervisor_started",
            worker_count=self.settings.worker_count,
            start_method=self.start_method,
        )
        for i in range(self.settings.worker_count):
            self._spawn(f"worker-{i}")

        while not self._stop_requested:
            for worker_id, process in list(self.processes.items()):
                if not process.is_alive():
                    exit_code = process.exitcode
                    dead_pid = process.pid
                    logger.warning(
                        "worker_died_respawning", worker_id=worker_id, exit_code=exit_code
                    )
                    process.join(timeout=1)
                    if dead_pid is not None:
                        # Otherwise the MultiProcessCollector keeps
                        # reporting this dead process's last-known
                        # counters forever — see metrics.py's docstring.
                        metrics.mark_process_dead(dead_pid, self.settings, METRICS_ROLE)
                    metrics.WORKER_RESTARTS.inc()
                    # A dead child's job (if any) is not "handled" by
                    # respawning — that's the reaper's job, running
                    # independently in services/reaper.py. The respawned
                    # process here is a brand new worker with an empty
                    # claim loop, not a resumption of anything.
                    self._spawn(worker_id)
            time.sleep(POLL_INTERVAL_SECONDS)

        self._drain()
        logger.info("supervisor_stopped")

    def _drain(self) -> None:
        logger.info("supervisor_draining", worker_count=len(self.processes))
        self.stop_event.set()

        deadline = time.monotonic() + DRAIN_TIMEOUT_SECONDS
        for worker_id, process in self.processes.items():
            remaining = max(0.0, deadline - time.monotonic())
            process.join(timeout=remaining)
            if process.is_alive():
                logger.warning("worker_did_not_drain_in_time_killing", worker_id=worker_id)
                process.kill()
                process.join(timeout=5)


def main() -> None:
    configure_logging()
    settings = get_settings()
    # Must happen before any child is spawned: children inherit whatever
    # PROMETHEUS_MULTIPROC_DIR this sets, and the directory must already
    # exist (and be free of stale files from a previous run) before the
    # first Counter/Histogram write happens anywhere in the process tree.
    metrics.init_multiprocess_dir(settings, METRICS_ROLE)
    start_metrics_server(settings, METRICS_ROLE, port=9100)
    WorkerSupervisor(settings).run_forever()


if __name__ == "__main__":
    main()
