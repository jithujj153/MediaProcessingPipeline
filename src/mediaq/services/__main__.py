"""Entry point for the `housekeeper` container: runs the delayed poller,
the reaper, and the reconciler concurrently in one lightweight process,
each on its own thread. They're independent enough (different Redis
keys, no shared mutable state) that threads are sufficient here — this
is I/O-bound housekeeping, not CPU-bound media processing, so the GIL is
a non-issue and a full multiprocessing supervisor (as used for the
worker pool) would be overkill.

Signal handling lives here and only here: `signal.signal()` can only be
called from a process's main thread, so this main() registers SIGTERM/
SIGINT handlers once, itself, and hands every service loop a shared
`threading.Event` to watch instead of letting each one register its own
handler (which is what `services/base.py`'s `ServiceLoop` does by
default when run standalone, e.g. `python -m mediaq.services.reaper`,
and what would raise `ValueError: signal only works in main thread of
the main interpreter` if attempted from these worker threads).
"""

from __future__ import annotations

import signal
import threading

from mediaq import metrics
from mediaq.config import get_settings
from mediaq.logging import configure_logging, get_logger
from mediaq.metrics_server import start_metrics_server
from mediaq.services import delayed_poller, reaper, reconciler

logger = get_logger(__name__)

METRICS_ROLE = "housekeeper"


def main() -> None:
    configure_logging()
    settings = get_settings()
    # Not strictly required for correctness here (these three loops are
    # threads sharing one process and one in-memory registry, not
    # separate OS processes), but calling it anyway keeps every
    # container's metrics bootstrap identical rather than one bespoke
    # exception, and means adding a second housekeeper *process* later
    # (e.g. running the reconciler standalone) wouldn't silently start
    # under-reporting.
    metrics.init_multiprocess_dir(settings, METRICS_ROLE)
    start_metrics_server(settings, METRICS_ROLE, port=9200)

    stop_event = threading.Event()

    def handle_signal(signum, _frame) -> None:
        logger.info("housekeeper_stop_requested", signal=signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    threads = [
        threading.Thread(
            target=delayed_poller.run,
            args=(settings, stop_event),
            name="delayed_poller",
            daemon=False,
        ),
        threading.Thread(
            target=reaper.run, args=(settings, stop_event), name="reaper", daemon=False
        ),
        threading.Thread(
            target=reconciler.run, args=(settings, stop_event), name="reconciler", daemon=False
        ),
    ]

    for t in threads:
        t.start()

    logger.info("housekeeper_started", threads=[t.name for t in threads])

    for t in threads:
        t.join()

    logger.info("housekeeper_stopped")


if __name__ == "__main__":
    main()
