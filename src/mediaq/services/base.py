"""A tiny shared shell for the housekeeping loops.

Every service here (reaper, delayed poller, reconciler) has the same
shape: do one batch of work, sleep briefly, repeat, and stop cleanly on
SIGTERM/SIGINT rather than mid-batch. Writing that loop three times with
three slightly different signal-handling bugs is exactly the kind of
repetition worth factoring out once, even in a portfolio project.
"""

from __future__ import annotations

import signal
import time
from collections.abc import Callable

from mediaq.logging import get_logger

logger = get_logger(__name__)


class ServiceLoop:
    def __init__(self, name: str, interval_seconds: float, tick: Callable[[], None]):
        self.name = name
        self.interval_seconds = interval_seconds
        self.tick = tick
        self._stop_requested = False

    def _handle_signal(self, signum, _frame):
        logger.info("service_stop_requested", service=self.name, signal=signum)
        self._stop_requested = True

    def run_forever(self) -> None:
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
        logger.info("service_started", service=self.name, interval_seconds=self.interval_seconds)

        while not self._stop_requested:
            started = time.monotonic()
            try:
                self.tick()
            except Exception:
                logger.exception("service_tick_failed", service=self.name)
            elapsed = time.monotonic() - started
            remaining = max(0.0, self.interval_seconds - elapsed)
            # Sleep in small slices so SIGTERM during a long idle wait is
            # still noticed promptly rather than after the full interval.
            slept = 0.0
            while slept < remaining and not self._stop_requested:
                nap = min(0.5, remaining - slept)
                time.sleep(nap)
                slept += nap

        logger.info("service_stopped", service=self.name)
