-- ack.lua
--
-- Marks a job completed, guarded by the fencing token minted at claim time.
-- If the token presented no longer matches the job's current token, this
-- job was reaped out from under the caller (it took too long, the reaper
-- decided it was dead, and reassigned it a fresh token) — so the ack is
-- refused rather than blindly trusted. Without this check, a worker that
-- was merely *slow* (not actually crashed) could finish after being reaped
-- and silently mark a job "completed" that a second, reaped-and-retried
-- worker is now also processing: exactly the double-processing bug the
-- plan's idempotency section warns about.
--
-- KEYS[1] = job hash key
-- KEYS[2] = inflight deadlines zset key
--
-- ARGV[1] = job_id
-- ARGV[2] = claim_token
-- ARGV[3] = now_ms
--
-- Returns 'ok' on success, 'fenced' if the token didn't match.

local current_token = redis.call('HGET', KEYS[1], 'claim_token')
if not current_token or current_token == '' or current_token ~= ARGV[2] then
  return 'fenced'
end

redis.call('ZREM', KEYS[2], ARGV[1])
redis.call('HSET', KEYS[1], 'status', 'completed', 'updated_at_ms', ARGV[3])

return 'ok'
