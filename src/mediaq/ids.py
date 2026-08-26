"""ID generation.

UUIDv7 (time-ordered) is used instead of UUIDv4 for job/trace IDs: it sorts
chronologically as a plain string, which makes ad-hoc Redis SCAN/KEYS
debugging and Postgres index locality noticeably better than random UUIDs,
at zero cost.
"""

from __future__ import annotations

import os
import time
import uuid


def uuid7() -> str:
    """Generate a UUIDv7 string (RFC 9562). Falls back to a manual
    construction since some stdlib versions predate native uuid7() support.
    """
    if hasattr(uuid, "uuid7"):
        return str(uuid.uuid7())  # type: ignore[attr-defined]

    unix_ts_ms = int(time.time() * 1000)
    rand_bytes = os.urandom(10)

    ts_bytes = unix_ts_ms.to_bytes(6, byteorder="big")
    ver_and_rand_a = (0x7 << 12) | (int.from_bytes(rand_bytes[0:2], "big") & 0x0FFF)
    variant_and_rand_b = (0x2 << 62) | (int.from_bytes(rand_bytes[2:10], "big") & 0x3FFFFFFFFFFFFFFF)

    as_int = (
        int.from_bytes(ts_bytes, "big") << 80
        | ver_and_rand_a << 64
        | variant_and_rand_b
    )
    return str(uuid.UUID(int=as_int))


def new_job_id() -> str:
    return f"job_{uuid7()}"


def new_trace_id() -> str:
    return f"trc_{uuid7()}"


def new_claim_token() -> str:
    return uuid.uuid4().hex
