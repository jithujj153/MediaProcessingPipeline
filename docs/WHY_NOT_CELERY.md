# Why not Celery (or RQ, or SQS)?

The honest answer: **in a real production system, you should almost always reach for one of
these instead of building a queue from scratch.** This document exists to say that plainly, and
then explain why this project builds one anyway.

## What you'd give up by building your own

- **Years of edge-case hardening.** Celery in particular has solved problems this project
  doesn't even attempt — task revocation across a distributed worker fleet, multiple broker
  backends, chord/chain/group task composition, rate limiting per task type, and a large
  ecosystem of monitoring tooling (Flower, Celery events).
- **Community-vetted correctness.** The fencing-token/heartbeat/reaper design here is correct as
  far as this project's test suite can prove, but it hasn't been exercised by thousands of
  production deployments across a decade the way Celery's visibility-timeout and
  acknowledgment semantics have.
- **Faster time to a working system.** `celery -A myapp worker` with a Redis or RabbitMQ broker
  gets you priority queues, retries, and a result backend in an afternoon. This project took
  eight build phases to get there deliberately, because the mechanics were the point.
- **Broker flexibility.** Celery and RQ both support swapping brokers (Redis, RabbitMQ, SQS)
  without touching task code. This project is intentionally, permanently coupled to Redis's
  specific primitives (Lua scripting, sorted sets, `TIME`) — that coupling is exactly what makes
  the atomicity and fencing guarantees possible to build and to explain, but it is a real,
  permanent cost, not a temporary one.

## Why build one anyway

Because the parts that make a job queue *reliable* — atomic claim/ack, fencing tokens against
zombie workers, heartbeat-based visibility extension, crash recovery via a reaper, exponential
backoff with jitter — are exactly the parts a framework abstracts away from you. Using Celery
teaches you Celery's API. It doesn't require you to reason about what happens when a worker is
killed between claiming a job and acknowledging it, because Celery already solved that and
hides the solution behind `task.delay()`.

This project exists to make that reasoning unavoidable and then prove it, in CI, with a test
that actually `SIGKILL`s a worker mid-job and asserts the system recovers exactly once with no
duplicate output (`tests/chaos/test_crash_recovery.py`). That test — executable, not just
described — is the entire thesis of the project.

## When each is the right choice

| Situation | Right choice |
|---|---|
| Building a real product with a deadline | Celery / RQ / SQS. Don't rebuild this. |
| Team already runs RabbitMQ or needs broker portability | Celery |
| Need task composition (chains, chords, rate limits) | Celery |
| Want to *understand*, not just use, how a reliable queue works | Build one — this project |
| Interviewing for a backend/infra role and want to demonstrate you understand distributed-systems primitives, not just a framework's API | Build one — this project |

## What this project proves that "I used Celery" alone doesn't

- You can explain *why* `BRPOPLPUSH`/`BLMOVE` can't express weighted priority across queues, not
  just that a library has a priority feature.
- You can explain the exact race a fencing token closes, because you had to design the token
  scheme yourself, not just read that "Celery has `acks_late`".
- You have a measured recovery rate under repeated kill-and-recover runs
  ([`BENCHMARKS.md`](BENCHMARKS.md)), not an assumed one.
- You understand where the durability boundary actually is (Redis `appendfsync everysec`'s
  ~1-second window), because you configured it yourself instead of trusting a managed broker's
  defaults sight-unseen.
