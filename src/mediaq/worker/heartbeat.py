"""A background heartbeat thread, run alongside a worker's processing of a
single job.

A plain `threading.Thread`, not a second process: heartbeating is a
lightweight, I/O-bound Redis call, and it needs no isolation from the
(CPU-bound) processing happening in the same process — Pillow/ffmpeg calls
release the GIL while doing their own C-level work, so this thread gets
scheduled without contention.
"""

from __future__ import annotations

import threading

from mediaq.logging import get_logger
from mediaq.queue.client import QueueClient

logger = get_logger(__name__)


class HeartbeatThread:
    def __init__(
        self, queue_client: QueueClient, job_id: str, claim_token: str, interval_seconds: float
    ):
        self.queue_client = queue_client
        self.job_id = job_id
        self.claim_token = claim_token
        self.interval_seconds = interval_seconds
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"heartbeat-{job_id}")

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            try:
                ok = self.queue_client.heartbeat(self.job_id, self.claim_token)
            except Exception:
                logger.exception("heartbeat_call_failed", job_id=self.job_id)
                continue
            if not ok:
                # Fenced: this job was reaped out from under us. Nothing
                # more for the heartbeat to do — the main processing loop
                # will discover this too when it tries to ack/nack.
                logger.warning("heartbeat_fenced_stopping", job_id=self.job_id)
                return

    def stop(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=5)
