"""The mixed-tier workload every benchmark run drives.

Kept as data, not inline in `load.py`, so `report.py` and any future
scenario (e.g. "critical-only surge") can reuse the same tier→API-key
mapping without duplicating it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TierProfile:
    tier: str
    api_key: str
    # Relative share of generated load — not a hard percentage, just a
    # weight passed to random.choices, mirroring how real traffic mixes
    # tiers rather than arriving in neat round-robin order.
    weight: int


# Matches .env.example's demo API keys (see docs/RUNBOOK.md for how to
# add more). Bulk needs its own key added there — see the "bulk" entry.
DEFAULT_PROFILES: tuple[TierProfile, ...] = (
    TierProfile(tier="critical", api_key="demo-premium-key", weight=1),
    TierProfile(tier="standard", api_key="demo-free-key", weight=2),
    TierProfile(tier="bulk", api_key="demo-bulk-key", weight=3),
)

# Ramp of concurrent in-flight clients — chosen to be small enough to run
# in a couple of minutes on a laptop-sized worker_count=4 deployment, but
# wide enough to show queueing behaviour show up once concurrency
# exceeds available workers.
DEFAULT_CONCURRENCY_LEVELS: tuple[int, ...] = (2, 5, 10, 20)

# Jobs completed per concurrency level, per client — total load per level
# is CONCURRENCY * JOBS_PER_CLIENT.
DEFAULT_JOBS_PER_CLIENT = 5
