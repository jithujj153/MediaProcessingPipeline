-- enqueue.lua
--
-- Atomically creates a job's hash and pushes it onto its tier's queue, plus
-- a doorbell token so idle workers blocking on the wake list wake up
-- immediately. Both writes happen in one Redis command (EVAL is always
-- single-threaded on the server) so a job can never exist in the queue
-- without a hash, or vice versa.
--
-- Idempotent by job_id: if the hash already exists this is a no-op and
-- returns 0. This is what makes the API-layer's outbox-lite pattern safe —
-- the reconciler can call this again for a job it isn't sure got enqueued
-- without risking a duplicate.
--
-- KEYS[1] = job hash key            (mediaq:job:{id})
-- KEYS[2] = tier queue key          (mediaq:q:{tier})
-- KEYS[3] = wake doorbell list key  (mediaq:q:wake)
--
-- ARGV[1] = job_id
-- ARGV[2] = job_type
-- ARGV[3] = tier
-- ARGV[4] = payload_json
-- ARGV[5] = max_attempts
-- ARGV[6] = now_ms
-- ARGV[7] = trace_id
-- ARGV[8] = schema_version
--
-- Returns 1 if newly enqueued, 0 if the job_id already existed.

if redis.call('EXISTS', KEYS[1]) == 1 then
  return 0
end

redis.call('HSET', KEYS[1],
  'schema_version', ARGV[8],
  'job_id', ARGV[1],
  'job_type', ARGV[2],
  'tier', ARGV[3],
  'payload', ARGV[4],
  'status', 'queued',
  'attempt', '0',
  'max_attempts', ARGV[5],
  'claim_token', '',
  'worker_id', '',
  'trace_id', ARGV[7],
  'last_error', '',
  'created_at_ms', ARGV[6],
  'updated_at_ms', ARGV[6]
)

redis.call('LPUSH', KEYS[2], ARGV[1])

-- Doorbell: keep this list at length 1. Workers only care "did something
-- change", never about the exact count of pending doorbells.
redis.call('LPUSH', KEYS[3], '1')
redis.call('LTRIM', KEYS[3], 0, 0)

return 1
