-- claim.lua
--
-- Atomically claims exactly one job using weighted round-robin across
-- tiers, with strict-priority fallback so a momentarily-empty
-- higher-weight slot never wastes a claim while lower tiers have work
-- waiting behind it.
--
-- Why this exists instead of BRPOPLPUSH/BLMOVE: those commands block on a
-- *single* key. There is no way to express "mostly prefer critical, but
-- guarantee bulk gets served sometimes" against one key — you would need
-- three separate blocking calls racing each other, which cannot express a
-- weighting either. So selection has to happen server-side, atomically,
-- across all three tier lists at once. That is exactly what EVAL gives us:
-- the whole "pick a tier, pop, mark in-flight, mint a fencing token" unit
-- runs as a single uninterruptible step.
--
-- The weighting itself: a monotonic counter (KEYS[1]) is advanced by one on
-- every claim call, mod the total weight, producing a repeating cycle like
-- [critical, critical, critical, standard, standard, bulk] for weights
-- 3/2/1. That cycle position picks the *first* tier to try; if it's empty,
-- we fall back to trying every tier in strict priority order so no claim
-- attempt is ever wasted just because its assigned slot was momentarily
-- dry.
--
-- KEYS[1] = wrr cursor key (a plain INCR counter)
-- KEYS[2] = inflight deadlines zset key
-- KEYS[3..3+n-1] = tier queue keys, in strict priority order (highest first)
--
-- ARGV[1] = now_ms
-- ARGV[2] = worker_id
-- ARGV[3] = claim_token   (minted by the Python caller — Lua has no good
--                           source of randomness, and we want claim tokens
--                           to be real UUIDs, not something derived from
--                           the server clock)
-- ARGV[4] = visibility_timeout_ms
-- ARGV[5] = job_key_prefix (e.g. "mediaq:job:") — the one place this script
--                           has to build a key by string concatenation,
--                           because the job_id isn't known until after the
--                           pop. Noted in docs/LEARNING_PATH.md as the one
--                           spot that would need adjusting for a sharded
--                           Redis Cluster deployment (hash tags).
-- ARGV[6] = n (number of tiers)
-- ARGV[7 .. 7+n-1] = weights, aligned positionally with KEYS[3..]
--
-- Returns nil if every tier was empty, otherwise an array:
-- {job_id, job_type, tier, payload_json, attempt, max_attempts,
--  claim_token, trace_id, schema_version}

local now_ms = tonumber(ARGV[1])
local worker_id = ARGV[2]
local claim_token = ARGV[3]
local visibility_timeout_ms = tonumber(ARGV[4])
local job_key_prefix = ARGV[5]
local n = tonumber(ARGV[6])

local weights = {}
local total_weight = 0
for i = 1, n do
  weights[i] = tonumber(ARGV[6 + i])
  total_weight = total_weight + weights[i]
end

local cursor = redis.call('INCR', KEYS[1])
local pos = cursor % total_weight

local primary_index = n
local acc = 0
for i = 1, n do
  acc = acc + weights[i]
  if pos < acc then
    primary_index = i
    break
  end
end

local job_id = redis.call('RPOP', KEYS[2 + primary_index])

if not job_id then
  for i = 1, n do
    if i ~= primary_index then
      job_id = redis.call('RPOP', KEYS[2 + i])
      if job_id then
        break
      end
    end
  end
end

if not job_id then
  return nil
end

local job_key = job_key_prefix .. job_id
local deadline = now_ms + visibility_timeout_ms

redis.call('ZADD', KEYS[2], deadline, job_id)

local attempt = redis.call('HINCRBY', job_key, 'attempt', 1)
redis.call('HSET', job_key,
  'status', 'processing',
  'claim_token', claim_token,
  'worker_id', worker_id,
  'updated_at_ms', now_ms
)

local payload = redis.call('HGET', job_key, 'payload')
local job_type = redis.call('HGET', job_key, 'job_type')
local tier = redis.call('HGET', job_key, 'tier')
local max_attempts = redis.call('HGET', job_key, 'max_attempts')
local trace_id = redis.call('HGET', job_key, 'trace_id')
local schema_version = redis.call('HGET', job_key, 'schema_version')

return {job_id, job_type, tier, payload, tostring(attempt), max_attempts,
        claim_token, trace_id, schema_version}
