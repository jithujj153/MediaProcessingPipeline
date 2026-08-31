-- dead_letter.lua
--
-- Unconditionally dead-letters a job regardless of remaining attempts.
-- Used for failures that are never worth retrying — e.g. a decompression
-- bomb (errors.UnsafeMediaError): retrying the exact same malicious/absurd
-- input five times with backoff wastes five worker-slots' worth of time to
-- arrive at the same, predictable rejection every time. This is
-- deliberately a separate script from nack.lua rather than a flag on it,
-- so "this failure is retryable" vs "this failure is categorically not"
-- stay visibly distinct call sites in worker/child.py.
--
-- Same fencing-token guard as ack/nack/heartbeat.
--
-- KEYS[1] = job hash key
-- KEYS[2] = inflight deadlines zset key
-- KEYS[3] = dlq list key
--
-- ARGV[1] = job_id
-- ARGV[2] = claim_token
-- ARGV[3] = now_ms
-- ARGV[4] = error_message
--
-- Returns 'dead_lettered' or 'fenced'.

local current_token = redis.call('HGET', KEYS[1], 'claim_token')
if not current_token or current_token == '' or current_token ~= ARGV[2] then
  return 'fenced'
end

redis.call('ZREM', KEYS[2], ARGV[1])
redis.call('HSET', KEYS[1], 'status', 'failed', 'last_error', ARGV[4], 'updated_at_ms', ARGV[3])
redis.call('LPUSH', KEYS[3], ARGV[1])

return 'dead_lettered'
