"""Entry point for the `housekeeper` container: runs the delayed poller,
the reaper, and (Phase 3) the reconciler concurrently in one lightweight
process, each on its own thread. They're independent enough (different
Redis keys, no shared mutable state) that threads are sufficient here —
this is I/O-bound housekeeping, not CPU-bound media processing, so the GIL
is a non-issue and a full multiprocessing supervisor (as used for the
worker pool) would be overkill.
"""

from __future__ import annotations

import threading

from mediaq.config import get_settings
from mediaq.logging import configure_logging, get_logger
from mediaq.services import delayed_poller, reaper

logger = get_logger(__name__)


def main() -> None:
    configure_logging()
    settings = get_settings()

    threads = [
        threading.Thread(target=delayed_poller.run, args=(settings,), name="delayed_poller", daemon=False),
        threading.Thread(target=reaper.run, args=(settings,), name="reaper", daemon=False),
    ]

    try:
        from mediaq.services import reconciler

        threads.append(
            threading.Thread(target=reconciler.run, args=(settings,), name="reconciler", daemon=False)
        )
    except ImportError:
        logger.info("reconciler_not_available_yet")

    for t in threads:
        t.start()

    logger.info("housekeeper_started", threads=[t.name for t in threads])

    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
