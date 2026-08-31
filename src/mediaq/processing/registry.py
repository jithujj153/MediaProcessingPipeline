"""The handler registry: one dict from JobType to a processing function.

This is the seam the plan's deferred ffmpeg/video-transcode work plugs
into later — `@register(JobType.TRANSCODE)` on a new function in a new
`processing/video.py` module is the entire integration cost, with nothing
else in worker/child.py needing to change. It's also why JobType.TRANSCODE
already exists in queue/models.py despite having no handler yet: the seam
is visible in the type system before it's implemented, not bolted on
later.
"""

from __future__ import annotations

from collections.abc import Callable

from mediaq.errors import UnsupportedJobTypeError
from mediaq.processing.result import Derivative
from mediaq.queue.models import ClaimedJob, JobType

Handler = Callable[[ClaimedJob, bytes], list[Derivative]]

_HANDLERS: dict[JobType, Handler] = {}


def register(job_type: JobType) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        _HANDLERS[job_type] = fn
        return fn

    return decorator


def get_handler(job_type: JobType) -> Handler:
    try:
        return _HANDLERS[job_type]
    except KeyError:
        raise UnsupportedJobTypeError(job_type.value) from None


def registered_job_types() -> list[JobType]:
    return list(_HANDLERS.keys())
