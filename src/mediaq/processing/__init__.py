"""Domain logic: turning a claimed job's payload into derivative files.

Nothing in here knows about Redis, Postgres, or S3 — handlers take raw
bytes in and return raw bytes out (queue/models.ClaimedJob + bytes ->
list[Derivative]), so they're trivially unit-testable and so a future
handler (ffmpeg transcode, see JobType.TRANSCODE) slots in the same way.
"""

from mediaq.processing import images  # noqa: F401  (import side effect: registers handlers)
