-- heartbeat.lua
--
-- Extends a job's visibility deadline while a worker is still actively
-- processing it. Without this, the visibility timeout has to be set long
-- enough to cover the slowest legitimate job (e.g. a large video transcode)
-- which then makes crash recovery slow for every *other*, faster job that
-- genuinely died. Heartbeating decouples "how long can a single job
-- legitimately run" from "how quickly do we notice a crash."
--
-- 'GT XX' on the ZADD is what makes this safe to call concurrently /
-- out of order: XX means only touch the score if the member already
-- exists (a reaped job has already been removed from this zset, so a late
-- heartbeat from a zombie worker becomes a no-op rather than resurrecting
-- a job the reaper already gave up on); GT means only move the deadline
-- forward, never backward.
--
-- Same fencing-token guard as ack/nack: if the token no longer matches,
-- this worker's job was already reaped, and the heartbeat is refused.
--
-- KEYS[1] = job hash key
-- KEYS[2] = inflight deadlines zset key
--
-- ARGV[1] = job_id
-- ARGV[2] = claim_token
-- ARGV[3] = new_deadline_ms
-- ARGV[4] = now_ms
--
-- Returns 'ok' or 'fenced'.

local current_token = redis.call('HGET', KEYS[1], 'claim_token')
if not current_token or current_token == '' or current_token ~= ARGV[2] then
  return 'fenced'
end

redis.call('ZADD', KEYS[2], 'GT', 'XX', ARGV[3], ARGV[1])
redis.call('HSET', KEYS[1], 'updated_at_ms', ARGV[4])

return 'ok'
