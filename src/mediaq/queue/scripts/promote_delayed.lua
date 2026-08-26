-- promote_delayed.lua
--
-- Moves every job whose backoff has elapsed (score <= now) out of the
-- delayed sorted set and back onto its tier's queue, in one batch. Run
-- repeatedly by services/delayed_poller.py on a ~1s loop.
--
-- Batched (LIMIT) rather than moving everything at once so one call can
-- never run long enough to block other Redis clients even if a huge
-- number of jobs become ready simultaneously (e.g. after an outage that
-- delayed thousands of jobs' retries to nearly the same moment).
--
-- KEYS[1] = delayed zset key
-- KEYS[2] = wake doorbell list key
--
-- ARGV[1] = now_ms
-- ARGV[2] = job_key_prefix   (e.g. "mediaq:job:")
-- ARGV[3] = queue_key_prefix (e.g. "mediaq:q:")
-- ARGV[4] = batch_size
--
-- Returns the number of jobs promoted.

local ready = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[4]))
local promoted = 0

for _, job_id in ipairs(ready) do
  redis.call('ZREM', KEYS[1], job_id)
  local job_key = ARGV[2] .. job_id
  if redis.call('EXISTS', job_key) == 1 then
    local tier = redis.call('HGET', job_key, 'tier')
    redis.call('HSET', job_key, 'status', 'queued', 'updated_at_ms', ARGV[1])
    redis.call('LPUSH', ARGV[3] .. tier, job_id)
    promoted = promoted + 1
  end
end

if promoted > 0 then
  redis.call('LPUSH', KEYS[2], '1')
  redis.call('LTRIM', KEYS[2], 0, 0)
end

return promoted
