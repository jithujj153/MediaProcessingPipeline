-- replay_dlq.lua
--
-- Admin operation: takes one job out of the dead letter queue, resets its
-- attempt counter, and pushes it straight back onto its tier's queue.
-- Wrapped in Lua so "remove from DLQ" and "re-enqueue" can't happen
-- half-done (e.g. crashing after the LREM but before the LPUSH would lose
-- the job entirely).
--
-- KEYS[1] = dlq list key
-- KEYS[2] = job hash key
--
-- ARGV[1] = job_id
-- ARGV[2] = queue_key_prefix (e.g. "mediaq:q:")
-- ARGV[3] = now_ms
--
-- Returns 'replayed', 'not_found' (not in the DLQ), or 'job_missing' (was
-- in the DLQ list but its hash is gone — should not happen, defensive only).

local removed = redis.call('LREM', KEYS[1], 1, ARGV[1])
if removed == 0 then
  return 'not_found'
end

if redis.call('EXISTS', KEYS[2]) == 0 then
  return 'job_missing'
end

local tier = redis.call('HGET', KEYS[2], 'tier')
redis.call('HSET', KEYS[2], 'status', 'queued', 'attempt', '0', 'last_error', '', 'updated_at_ms', ARGV[3])
redis.call('LPUSH', ARGV[2] .. tier, ARGV[1])

return 'replayed'
