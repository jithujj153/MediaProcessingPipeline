"""The queue core: Redis key namespace, job envelope, Lua scripts, and the
client that wraps them. Nothing in this package touches HTTP, Postgres, or
media processing — it is provably correct on its own, which is why it is
built and tested before any domain code exists (see docs/LEARNING_PATH.md).
"""
