"""testcontainers spins up a small "Ryuk" sidecar container that garbage
collects test containers if the test process dies uncleanly. On some Docker
Desktop setups (notably Windows) Ryuk's own port mapping fails to resolve
even though ordinary containers work fine — a known environment quirk, not
a problem with the containers under test. Disabling it just means we rely
on our own fixture teardown (`with RedisContainer(...) as container:`)
instead of the extra safety net, which is an acceptable tradeoff for a
short-lived test run.
"""

from __future__ import annotations

import os

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")
