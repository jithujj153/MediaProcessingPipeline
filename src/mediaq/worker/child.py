"""The worker's inner loop: claim -> download -> process -> upload -> ack.

Runs as a single long-lived function per OS process — worker/supervisor.py
spawns N of these. Deliberately independent processes, not a thread pool
inside one process: Pillow (and later ffmpeg) work is CPU-bound, and only
separate processes actually get separate cores, since the GIL serialises
CPU-bound Python threads onto one core regardless of thread count.

Shutdown is cooperative rather than signal-driven: the loop checks a
shared stop signal (either its own SIGTERM/SIGINT, or a
multiprocessing.Event set by the supervisor) once per claim() call — and
claim() itself is bounded (it blocks for at most `claim_block_seconds`), so
a worker never abandons an in-flight job to shut down: it finishes
claim -> process -> ack for whatever it's currently holding, then exits
before picking up anything new. This is what avoids the "no graceful
shutdown" gap the plan called out — an ordinary deploy no longer
manufactures reaper work for every in-flight job.
"""

from __future__ import annotations

import signal
import sys
import time
from typing import Protocol

from mediaq import metrics
from mediaq.config import Settings, get_settings
from mediaq.db.engine import get_session_factory
from mediaq.db.repository import JobRepository, MediaFileRepository
from mediaq.errors import ProcessingError, UnsafeMediaError, UnsupportedJobTypeError
from mediaq.ids import new_job_id
from mediaq.logging import configure_logging, get_logger
from mediaq.processing.registry import get_handler
from mediaq.processing.result import Derivative
from mediaq.queue.client import QueueClient
from mediaq.queue.models import ClaimedJob
from mediaq.redis_client import create_redis_client
from mediaq.storage.keys import derived_key
from mediaq.storage.object_store import ObjectStore
from mediaq.worker.heartbeat import HeartbeatThread

logger = get_logger(__name__)

CONTENT_TYPE_TO_EXTENSION = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


class StopSignal(Protocol):
    def is_set(self) -> bool: ...


class WorkerChild:
    def __init__(self, worker_id: str, settings: Settings | None = None):
        self.worker_id = worker_id
        self.settings = settings or get_settings()
        self.redis = create_redis_client(self.settings)
        self.queue_client = QueueClient(self.redis, self.settings)
        self.object_store = ObjectStore(self.settings)
        self.session_factory = get_session_factory(self.settings)
        self._stop_requested = False

    def _handle_signal(self, signum, _frame) -> None:
        logger.info("worker_stop_requested", worker_id=self.worker_id, signal=signum)
        self._stop_requested = True

    def run_forever(self, stop_signal: StopSignal | None = None) -> None:
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
        logger.info("worker_started", worker_id=self.worker_id)

        while not self._stop_requested and (stop_signal is None or not stop_signal.is_set()):
            self.queue_client.touch_worker_heartbeat(self.worker_id)
            claimed = self.queue_client.claim(
                self.worker_id, block_seconds=self.settings.claim_block_seconds
            )
            if claimed is None:
                continue
            self._process_one(claimed)

        logger.info("worker_stopped", worker_id=self.worker_id)

    def _sync_db(
        self, job_id: str, status: str, attempt: int | None = None, last_error: str | None = None
    ) -> None:
        try:
            with self.session_factory() as session:
                repo = JobRepository(session)
                repo.sync_status_from_redis(job_id, status, attempt=attempt, last_error=last_error)
                session.commit()
        except Exception:
            # A DB hiccup here must never crash the claim loop or leave a
            # job stuck in-flight in Redis — Redis's own state (status,
            # ack/nack outcome) already happened by the time this runs.
            # The row will simply lag until the next successful sync.
            logger.exception("db_sync_failed", job_id=job_id, status=status)

    def _process_one(self, claimed: ClaimedJob) -> None:
        log = logger.bind(
            job_id=claimed.job_id,
            worker_id=self.worker_id,
            job_type=claimed.job_type.value,
            attempt=claimed.attempt,
        )
        log.info("job_claimed")
        metrics.JOBS_CLAIMED.labels(tier=claimed.tier.value, job_type=claimed.job_type.value).inc()
        self._sync_db(claimed.job_id, "processing", attempt=claimed.attempt)

        heartbeat = HeartbeatThread(
            self.queue_client,
            claimed.job_id,
            claimed.claim_token,
            self.settings.heartbeat_interval_seconds,
        )
        heartbeat.start()
        started_at = time.monotonic()

        def observe(outcome: str) -> None:
            metrics.JOB_DURATION_SECONDS.labels(
                job_type=claimed.job_type.value, outcome=outcome
            ).observe(time.monotonic() - started_at)

        try:
            if self.settings.test_artificial_processing_delay_seconds > 0:
                # Test-only chaos hook — see config.py. No effect in normal
                # operation.
                time.sleep(self.settings.test_artificial_processing_delay_seconds)

            handler = get_handler(claimed.job_type)
            storage_key = claimed.payload.get("storage_key")
            if not storage_key:
                raise ProcessingError("payload missing 'storage_key'")

            original_bytes = self.object_store.download_bytes(storage_key)
            derivatives = handler(claimed, original_bytes)
            self._store_derivatives(claimed, derivatives)

            heartbeat.stop()
            ok = self.queue_client.ack(claimed.job_id, claimed.claim_token)
            if ok:
                log.info("job_completed", derivative_count=len(derivatives))
                observe("completed")
                self._sync_db(claimed.job_id, "completed", attempt=claimed.attempt)
            else:
                log.warning("job_completed_but_fenced_discarding_result")
                observe("fenced")

        except UnsafeMediaError as e:
            heartbeat.stop()
            log.warning("job_unsafe_media_dead_lettering", error=str(e))
            self.queue_client.dead_letter(claimed.job_id, claimed.claim_token, str(e))
            observe("dead_lettered")
            metrics.JOB_DEAD_LETTERED.labels(job_type=claimed.job_type.value).inc()
            self._sync_db(claimed.job_id, "failed", attempt=claimed.attempt, last_error=str(e))

        except (ProcessingError, UnsupportedJobTypeError) as e:
            heartbeat.stop()
            log.warning("job_failed_retryable", error=str(e))
            outcome = self.queue_client.nack(claimed.job_id, claimed.claim_token, str(e))
            observe(outcome)
            self._record_outcome_metrics(claimed, outcome)
            self._sync_status_for_nack_outcome(claimed, outcome, str(e))

        except Exception as e:  # noqa: BLE001 - must never crash the claim loop
            heartbeat.stop()
            log.exception("job_failed_unexpected")
            outcome = self.queue_client.nack(
                claimed.job_id, claimed.claim_token, f"unexpected error: {e}"
            )
            observe(outcome)
            self._record_outcome_metrics(claimed, outcome)
            self._sync_status_for_nack_outcome(claimed, outcome, str(e))

    def _record_outcome_metrics(self, claimed: ClaimedJob, outcome: str) -> None:
        if outcome == "retry_scheduled":
            metrics.JOB_RETRIES.labels(job_type=claimed.job_type.value).inc()
        elif outcome == "dead_lettered":
            metrics.JOB_DEAD_LETTERED.labels(job_type=claimed.job_type.value).inc()

    def _store_derivatives(self, claimed: ClaimedJob, derivatives: list[Derivative]) -> None:
        with self.session_factory() as session:
            media_repo = MediaFileRepository(session)
            for derivative in derivatives:
                extension = CONTENT_TYPE_TO_EXTENSION.get(derivative.content_type, "bin")
                key = derived_key(claimed.job_id, derivative.variant, extension)
                self.object_store.upload_bytes(key, derivative.content, derivative.content_type)
                media_repo.add(
                    media_file_id=new_job_id(),
                    job_id=claimed.job_id,
                    storage_key=key,
                    file_type=derivative.content_type,
                    variant=derivative.variant,
                    width=derivative.width,
                    height=derivative.height,
                    size_bytes=len(derivative.content),
                )
            session.commit()

    def _sync_status_for_nack_outcome(
        self, claimed: ClaimedJob, outcome: str, error_message: str
    ) -> None:
        if outcome == "dead_lettered":
            self._sync_db(
                claimed.job_id, "failed", attempt=claimed.attempt, last_error=error_message
            )
        elif outcome == "retry_scheduled":
            self._sync_db(
                claimed.job_id, "retry_scheduled", attempt=claimed.attempt, last_error=error_message
            )
        # 'fenced': this job was reaped out from under us mid-processing.
        # Don't touch the DB row — whatever reclaimed the job (or the
        # reaper itself) is now the authority on its state.


def main() -> None:
    configure_logging()
    settings = get_settings()
    worker_id = sys.argv[1] if len(sys.argv) > 1 else f"worker-{time.time_ns()}"
    WorkerChild(worker_id, settings).run_forever()


if __name__ == "__main__":
    main()
