"""Deterministic storage keys.

`derived/{job_id}/{variant}.{ext}` is intentionally deterministic rather
than including e.g. a random suffix or timestamp: if a job is retried or
replayed from the DLQ and reprocesses the same original, the second run's
output *overwrites* the first's object at the same key instead of
accumulating an ever-growing pile of duplicate derivatives. This is the
other half of the idempotency story from queue/models — fencing tokens
stop two workers from *acting* on the same job concurrently, and
deterministic keys make it safe even if one somehow did.
"""

from __future__ import annotations


def original_key(job_id: str, filename: str) -> str:
    return f"originals/{job_id}/{filename}"


def derived_key(job_id: str, variant: str, extension: str) -> str:
    return f"derived/{job_id}/{variant}.{extension.lstrip('.')}"
