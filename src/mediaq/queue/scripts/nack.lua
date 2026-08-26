-- nack.lua
--
-- Reports a failed attempt. Atomically: clears the in-flight entry,
-- decides retry-vs-dead-letter by comparing attempt to max_attempts (both
-- already tracked in the job hash), and either schedules the job into the
-- delayed set at the caller-supplied ready_at, or pushes it to the DLQ.
-- All four of those state changes are one Redis round trip — the exact
-- "multi-step Redis operation" the original plan left non-atomic.
--
-- The backoff delay itself (ready_at_ms) is computed in Python
-- (queue/backoff.py) before calling this script, using Python's `random`
-- for jitter — real entropy, not Lua's weaker PRNG — since this path only
-- ever handles one job per call, so there's no cost to the extra
-- computation happening client-side.
--
-- Same fencing-token guard as ack.lua: a reaped job's original worker
-- calling nack() late gets refused, not honoured.
--
-- KEYS[1] = job hash key
-- KEYS[2] = inflight deadlines zset key
-- KEYS[3] = delayed zset key
-- KEYS[4] = dlq list key
--
-- ARGV[1] = job_id
-- ARGV[2] = claim_token
-- ARGV[3] = now_ms
-- ARGV[4] = ready_at_ms
-- ARGV[5] = error_message
--
-- Returns 'retry_scheduled', 'dead_lettered', or 'fenced'.

local current_token = redis.call('HGET', KEYS[1], 'claim_token')
if not current_token or current_token == '' or current_token ~= ARGV[2] then
  return 'fenced'
end

redis.call('ZREM', KEYS[2], ARGV[1])

local attempt = tonumber(redis.call('HGET', KEYS[1], 'attempt')) or 0
local max_attempts = tonumber(redis.call('HGET', KEYS[1], 'max_attempts')) or 1

if attempt >= max_attempts then
  redis.call('HSET', KEYS[1], 'status', 'failed', 'last_error', ARGV[5], 'updated_at_ms', ARGV[3])
  redis.call('LPUSH', KEYS[4], ARGV[1])
  return 'dead_lettered'
else
  redis.call('HSET', KEYS[1], 'status', 'retry_scheduled', 'last_error', ARGV[5], 'updated_at_ms', ARGV[3])
  redis.call('ZADD', KEYS[3], ARGV[4], ARGV[1])
  return 'retry_scheduled'
end
