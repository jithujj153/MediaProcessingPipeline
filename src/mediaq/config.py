"""Centralised, typed configuration.

Every tunable in the system (timeouts, weights, limits, credentials) is
declared here and nowhere else, loaded from environment variables / a local
.env file via pydantic-settings. Code should never read os.environ directly —
that would scatter the truth about "what can be tuned" across the codebase.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# `prometheus_client` decides, once and for the lifetime of the process,
# whether multiprocess mode is even possible at all — that decision is
# made the moment `prometheus_client` (or any of its submodules) is
# first imported, by checking whether the literal `PROMETHEUS_MULTIPROC_DIR`
# environment variable is present. Worse: for a metric with no labels
# (e.g. `mediaq_worker_restarts_total`), the on-disk file backing it is
# opened *eagerly at Counter()/Histogram() construction*, not lazily on
# first write — so the directory must already exist, with the final env
# var value already set, before `mediaq.metrics`'s module-level metric
# definitions execute. config.py is the first mediaq module every
# entrypoint imports (nothing else can construct `Settings` without it),
# which makes this the one place guaranteed to run early enough. Docker
# Compose already sets the real (bare, un-prefixed) env var directly for
# the api/worker/housekeeper containers before Python even starts —
# `setdefault` leaves that untouched and only supplies a default for
# bare local runs (`mediaq worker`, `mediaq api`, tests).
#
# `Settings.prometheus_multiproc_dir` below reads back this exact same
# env var (see its `default_factory`) rather than hardcoding its own
# separate default string — the two must never be able to disagree, or
# `metrics.py`'s `MultiProcessCollector` ends up pointed at an empty
# directory while every Counter/Histogram is actually writing to the one
# the env var really named (see metrics.py's own docstring for why that
# resolution has to be "the env var wins").
os.environ.setdefault("PROMETHEUS_MULTIPROC_DIR", os.path.abspath("./.prometheus_multiproc"))
os.makedirs(os.environ["PROMETHEUS_MULTIPROC_DIR"], exist_ok=True)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MEDIAQ_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Redis ---
    redis_url: str = "redis://localhost:6379/0"
    redis_key_prefix: str = "mediaq"

    # --- Postgres ---
    database_url: str = "postgresql+psycopg://mediaq:mediaq@localhost:5432/mediaq"

    # --- S3 / MinIO ---
    s3_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "mediaq"
    s3_secret_key: str = "mediaq123456"
    s3_bucket: str = "mediaq"
    s3_region: str = "us-east-1"
    s3_public_endpoint_url: str = "http://localhost:9000"

    # --- Queue tuning ---
    queue_weights_critical: int = 3
    queue_weights_standard: int = 2
    queue_weights_bulk: int = 1
    visibility_timeout_seconds: int = 300
    heartbeat_interval_seconds: int = 15
    max_attempts: int = 5
    backoff_base_seconds: float = 2.0
    backoff_cap_seconds: float = 300.0
    max_queue_depth_per_tier: int = 10_000

    # --- Worker ---
    worker_count: int = 4
    worker_start_method: str = "auto"  # auto | fork | forkserver | spawn
    claim_block_seconds: int = 5

    # --- API ---
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    enable_chaos_endpoint: bool = False
    api_keys_json: str = "{}"

    # --- Test-only chaos hook ---
    # Deliberately explicit and env-gated (defaults to a no-op), same spirit
    # as the chaos endpoint planned for the API in Phase 5: lets
    # tests/chaos/test_supervisor_recovery.py force a worker to still be
    # holding a job when it gets SIGKILLed, without needing a real
    # multi-second image to make processing "naturally" slow. Never has any
    # effect unless a test explicitly sets it.
    test_artificial_processing_delay_seconds: float = 0.0

    # --- Observability ---
    log_level: str = "INFO"
    log_json: bool = True
    prometheus_multiproc_dir: str = Field(
        default_factory=lambda: os.environ["PROMETHEUS_MULTIPROC_DIR"]
    )

    @field_validator("api_keys_json")
    @classmethod
    def _validate_api_keys_json(cls, v: str) -> str:
        json.loads(v)  # fail fast on malformed config
        return v

    @property
    def tiers(self) -> tuple[str, ...]:
        return ("critical", "standard", "bulk")

    @property
    def tier_weights(self) -> dict[str, int]:
        return {
            "critical": self.queue_weights_critical,
            "standard": self.queue_weights_standard,
            "bulk": self.queue_weights_bulk,
        }

    @property
    def api_keys(self) -> dict[str, dict]:
        return json.loads(self.api_keys_json)


@lru_cache
def get_settings() -> Settings:
    """Process-wide singleton. Cached so every module sees identical config
    without needing it threaded through every function call."""
    return Settings()
