"""A standalone process used only by tests/chaos/test_crash_recovery.py.

Claims exactly one job, announces what it claimed on stdout, then hangs
forever *without ever heartbeating or acking* — standing in for a worker
that has crashed mid-job. The test harness SIGKILLs (or, on Windows,
forcibly terminates) this process from the outside, then verifies the
reaper notices and recovers the job.

This is deliberately independent of the real worker implementation
(worker/child.py, built in Phase 4) — the point of this test is that the
*queue* is crash-safe on its own, provably, before any domain/processing
code exists. A second chaos test added in Phase 4 exercises the real
worker supervisor the same way.
"""

from __future__ import annotations

import json
import sys

from mediaq.config import Settings
from mediaq.queue.client import QueueClient
from mediaq.redis_client import create_redis_client


def main() -> None:
    worker_id = sys.argv[1]
    # All other settings (redis_url, key_prefix, timeouts) come from
    # MEDIAQ_*-prefixed environment variables the test harness sets before
    # spawning this process — see chaos_env() in test_crash_recovery.py —
    # so this child sees exactly the same tunables as the test's own
    # QueueClient instance, not silently-different defaults.
    settings = Settings(_env_file=None)
    redis = create_redis_client(settings)
    queue_client = QueueClient(redis, settings)

    claimed = queue_client.claim(worker_id, block_seconds=10)
    if claimed is None:
        print(json.dumps({"error": "no job available"}), flush=True)
        sys.exit(1)

    print(json.dumps({"job_id": claimed.job_id, "claim_token": claimed.claim_token}), flush=True)

    # "Processing" that never finishes, never heartbeats, never acks —
    # exactly what a crashed worker looks like from the queue's point of
    # view. The test kills this process shortly after this point.
    import time

    time.sleep(3600)


if __name__ == "__main__":
    main()
