"""EVALSHA caching with NOSCRIPT recovery.

Redis lets you send a Lua script's SHA1 instead of its full source
(`EVALSHA`), which matters once scripts run thousands of times a second.
The catch: if Redis restarts, or `SCRIPT FLUSH` runs, or you're talking to a
freshly-started replica that hasn't seen the script yet, the SHA is
unknown and Redis raises NOSCRIPT. redis-py's own `Script` helper already
handles this, but the mechanics are worth having built once by hand — this
is exactly the kind of "the library does this for you" detail that's easy
to hand-wave past without understanding, which is the whole thesis of this
project.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from redis import Redis
from redis.exceptions import NoScriptError

SCRIPTS_DIR = Path(__file__).parent / "scripts"


class LuaScript:
    def __init__(self, name: str):
        self.name = name
        self.source = (SCRIPTS_DIR / f"{name}.lua").read_text(encoding="utf-8")
        self.sha = hashlib.sha1(self.source.encode("utf-8")).hexdigest()  # noqa: S324

    def execute(self, client: Redis, keys: list[str], args: list):
        try:
            return client.evalsha(self.sha, len(keys), *keys, *args)
        except NoScriptError:
            loaded_sha = client.script_load(self.source)
            if loaded_sha != self.sha:
                # Would only happen if Redis computes SHA1 differently than
                # we do, which it doesn't — this is a defensive tripwire,
                # not an expected path.
                raise RuntimeError(
                    f"script hash mismatch for {self.name}: expected {self.sha}, "
                    f"redis computed {loaded_sha}"
                ) from None
            return client.evalsha(self.sha, len(keys), *keys, *args)


class ScriptRegistry:
    """Loads each .lua file at most once per process and caches the
    resulting LuaScript, so repeated calls don't re-read from disk."""

    def __init__(self):
        self._scripts: dict[str, LuaScript] = {}

    def get(self, name: str) -> LuaScript:
        if name not in self._scripts:
            self._scripts[name] = LuaScript(name)
        return self._scripts[name]
