"""Exponential backoff with full jitter.

`delay = min(base * 2^(attempt-1), cap)`, then a *full* jitter draw —
`uniform(0, delay)` — rather than e.g. `delay +/- 10%`. Full jitter is the
detail worth understanding, not just the exponential part: if ten jobs fail
at the same instant (e.g. a downstream dependency blipped) and everyone
retries at `base * 2^attempt` with only a small jitter, they all retry in a
tight cluster and re-create the exact spike that caused the failure. Full
jitter spreads retries across the *entire* window from zero up to the
capped delay, which is what actually smooths out a thundering herd.

This is a pure function specifically so it can be property-tested — see
tests/unit/test_backoff.py — independent of Redis, workers, or anything
else. `reap.lua` re-implements the same shape in Lua for the batch reaper
path (documented there); this function is the single source of truth for
python-side retries.
"""

from __future__ import annotations

import random


def compute_backoff_seconds(attempt: int, base_seconds: float, cap_seconds: float) -> float:
    """`attempt` is 1-indexed: the attempt number that just failed. Returns
    the number of seconds to wait before the job becomes eligible again."""
    attempt = max(attempt, 1)
    raw = base_seconds * (2 ** (attempt - 1))
    capped = min(raw, cap_seconds)
    return random.uniform(0, capped)


def compute_ready_at_ms(now_ms: int, attempt: int, base_seconds: float, cap_seconds: float) -> int:
    delay_seconds = compute_backoff_seconds(attempt, base_seconds, cap_seconds)
    return now_ms + int(delay_seconds * 1000)


def max_possible_delay_seconds(attempt: int, base_seconds: float, cap_seconds: float) -> float:
    """The upper bound compute_backoff_seconds could return for this
    attempt — used by tests to assert the jitter draw never exceeds it."""
    attempt = max(attempt, 1)
    return min(base_seconds * (2 ** (attempt - 1)), cap_seconds)
