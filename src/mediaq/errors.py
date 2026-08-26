"""Exception hierarchy shared across the whole codebase.

Keeping these in one file (rather than scattered per-module exceptions)
makes it possible for the API layer to translate any queue/db/storage error
into the right HTTP status with a single import.
"""

from __future__ import annotations


class MediaQError(Exception):
    """Base class for all mediaq-specific errors."""


# --- Queue errors ---


class QueueError(MediaQError):
    pass


class InvalidTierError(QueueError):
    def __init__(self, tier: str, valid: tuple[str, ...]):
        super().__init__(f"invalid tier '{tier}', expected one of {valid}")
        self.tier = tier


class QueueFullError(QueueError):
    def __init__(self, tier: str, depth: int, limit: int):
        super().__init__(f"tier '{tier}' at capacity ({depth}/{limit})")
        self.tier = tier
        self.depth = depth
        self.limit = limit


class FencingTokenMismatchError(QueueError):
    """Raised when a worker's claim_token no longer matches the job's
    current token — i.e. the job was reaped and reassigned out from under
    it. This is a *correctness* signal, not a bug: the right response is
    always to stop touching the job, not to retry."""

    def __init__(self, job_id: str):
        super().__init__(f"claim token mismatch for job {job_id} (job was reaped)")
        self.job_id = job_id


class JobNotFoundError(QueueError):
    def __init__(self, job_id: str):
        super().__init__(f"job {job_id} not found")
        self.job_id = job_id


# --- Processing errors ---


class ProcessingError(MediaQError):
    """Raised by processing handlers for failures that should count as a
    normal retryable attempt failure (as opposed to a bug in our code)."""


class UnsupportedJobTypeError(ProcessingError):
    def __init__(self, job_type: str):
        super().__init__(f"no handler registered for job_type '{job_type}'")
        self.job_type = job_type


class UnsafeMediaError(ProcessingError):
    """Raised for e.g. decompression-bomb-sized images. Deliberately not
    retried — dead-letter immediately regardless of attempt count."""


# --- Storage errors ---


class StorageError(MediaQError):
    pass


# --- Auth errors ---


class AuthError(MediaQError):
    pass


class InvalidApiKeyError(AuthError):
    pass
