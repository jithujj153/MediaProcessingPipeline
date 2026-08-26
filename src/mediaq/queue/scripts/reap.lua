-- reap.lua
--
-- The single most important script in this project. Scans the in-flight
-- sorted set for jobs whose visibility deadline has passed — meaning the
-- worker holding them almost certainly crashed, since a healthy worker
-- would have heartbeated the deadline forward — and, for each one:
-- invalidates its fencing token (so the dead worker's eventual, late
-- ack/nack/heartbeat is rejected), then either schedules a retry with
-- backoff or dead-letters it if attempts are exhausted. All atomic, all in
-- one round trip, batched so a huge backlog of expired jobs can't make one
-- call block everything else.
--
-- Jitter here uses Lua's math.random() rather than Python's, because this
-- script handles a *batch* of jobs server-side in one round trip — asking
-- Python for a fresh random value per job would mean N round trips instead
-- of one, defeating the point. (Contrast with nack.lua, which handles one
-- job per call and so takes its jittered ready_at from Python instead.)
-- Redis replicates EVAL side effects (the actual redis.call writes), not
-- the script's random draws, so this stays deterministic and safe from a
-- replication-consistency standpoint even though math.random() itself is
-- not seeded from anything.
--
-- KEYS[1] = inflight deadlines zset key
-- KEYS[2] = delayed zset key
-- KEYS[3] = dlq list key
--
-- ARGV[1] = now_ms
-- ARGV[2] = job_key_prefix (e.g. "mediaq:job:")
-- ARGV[3] = batch_size
-- ARGV[4] = backoff_base_ms
-- ARGV[5] = backoff_cap_ms
-- ARGV[6] = reap_reason (stored as last_error, e.g. "reaper: visibility
--           timeout exceeded, worker presumed crashed")
--
-- Returns an array of "{job_id}:{outcome}" strings, outcome being
-- "retry_scheduled" or "dead_lettered".

local expired = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[3]))
local outcomes = {}

for _, job_id in ipairs(expired) do
  redis.call('ZREM', KEYS[1], job_id)
  local job_key = ARGV[2] .. job_id

  if redis.call('EXISTS', job_key) == 1 then
    -- Invalidate the fencing token: this is what makes a late ack from the
    -- crashed (or merely very slow) worker harmless. See
    -- errors.FencingTokenMismatchError.
    redis.call('HSET', job_key, 'claim_token', '', 'worker_id', '', 'last_error', ARGV[6])

    local attempt = tonumber(redis.call('HGET', job_key, 'attempt')) or 0
    local max_attempts = tonumber(redis.call('HGET', job_key, 'max_attempts')) or 1

    if attempt >= max_attempts then
      redis.call('HSET', job_key, 'status', 'failed', 'updated_at_ms', ARGV[1])
      redis.call('LPUSH', KEYS[3], job_id)
      table.insert(outcomes, job_id .. ':dead_lettered')
    else
      local base = tonumber(ARGV[4])
      local cap = tonumber(ARGV[5])
      local raw = base * (2 ^ (attempt - 1))
      if raw > cap then
        raw = cap
      end
      local jitter_ms = math.floor(math.random() * raw)
      local ready_at = tonumber(ARGV[1]) + jitter_ms
      redis.call('HSET', job_key, 'status', 'retry_scheduled', 'updated_at_ms', ARGV[1])
      redis.call('ZADD', KEYS[2], ready_at, job_id)
      table.insert(outcomes, job_id .. ':retry_scheduled')
    end
  end
end

return outcomes
