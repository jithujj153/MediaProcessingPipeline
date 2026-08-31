"""Asyncio load driver: ramped concurrency, mixed tiers, real HTTP.

Usage (against a running `docker compose up` stack):

    python -m bench.load --base-url http://localhost:8000 --out bench/results/latest.json

For each concurrency level in `scenarios.DEFAULT_CONCURRENCY_LEVELS`, spins
up that many concurrent "clients", each of which repeatedly: picks a tier
(weighted per `scenarios.DEFAULT_PROFILES`), uploads a tiny generated JPEG
via `/uploads/proxy` (so no local file dependency), then polls
`/jobs/{id}` until the job reaches a terminal status. Wall-clock
end-to-end latency (upload request sent -> job observed `completed`) is
what gets recorded — not just HTTP response time for the initial POST,
which would only measure "how fast the API accepts work" and completely
miss whether the queue backs up under load.

Deliberately does not touch the queue/worker internals directly (no
`QueueClient` import) — this measures the same experience a real
integrator gets, including the tier-priority story: at high concurrency,
`critical`'s p95 should stay far below `bulk`'s.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import random
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
from PIL import Image

from bench.scenarios import (
    DEFAULT_CONCURRENCY_LEVELS,
    DEFAULT_JOBS_PER_CLIENT,
    DEFAULT_PROFILES,
    TierProfile,
)

POLL_INTERVAL_SECONDS = 0.2
POLL_TIMEOUT_SECONDS = 120
TERMINAL_STATUSES = {"completed", "failed"}


@dataclass
class JobResult:
    tier: str
    status: str
    latency_seconds: float


@dataclass
class LevelResult:
    concurrency: int
    wall_seconds: float
    jobs: list[JobResult]

    @property
    def throughput_per_second(self) -> float:
        completed = sum(1 for j in self.jobs if j.status == "completed")
        return completed / self.wall_seconds if self.wall_seconds > 0 else 0.0


def _make_test_image() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), color=(200, 40, 40)).save(buf, format="JPEG")
    return buf.getvalue()


async def _run_one_job(
    client: httpx.AsyncClient, profile: TierProfile, image_bytes: bytes
) -> JobResult:
    started = time.monotonic()
    files = {"file": ("bench.jpg", image_bytes, "image/jpeg")}
    resp = await client.post(
        "/uploads/proxy",
        headers={"X-API-Key": profile.api_key},
        data={"job_type": "thumbnail"},
        files=files,
    )
    resp.raise_for_status()
    job_id = resp.json()["job_id"]

    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    status = "timeout"
    while time.monotonic() < deadline:
        status_resp = await client.get(f"/jobs/{job_id}", headers={"X-API-Key": profile.api_key})
        status_resp.raise_for_status()
        status = status_resp.json()["status"]
        if status in TERMINAL_STATUSES:
            break
        await asyncio.sleep(POLL_INTERVAL_SECONDS)

    return JobResult(tier=profile.tier, status=status, latency_seconds=time.monotonic() - started)


async def _client_loop(
    client: httpx.AsyncClient,
    profiles: tuple[TierProfile, ...],
    jobs_per_client: int,
    image_bytes: bytes,
) -> list[JobResult]:
    weights = [p.weight for p in profiles]
    results = []
    for _ in range(jobs_per_client):
        profile = random.choices(profiles, weights=weights, k=1)[0]
        results.append(await _run_one_job(client, profile, image_bytes))
    return results


async def _run_level(
    base_url: str, concurrency: int, jobs_per_client: int, profiles: tuple[TierProfile, ...]
) -> LevelResult:
    image_bytes = _make_test_image()
    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        started = time.monotonic()
        batches = await asyncio.gather(
            *[
                _client_loop(client, profiles, jobs_per_client, image_bytes)
                for _ in range(concurrency)
            ]
        )
        wall = time.monotonic() - started

    jobs = [job for batch in batches for job in batch]
    return LevelResult(concurrency=concurrency, wall_seconds=wall, jobs=jobs)


async def run(
    base_url: str,
    concurrency_levels: tuple[int, ...],
    jobs_per_client: int,
    profiles: tuple[TierProfile, ...],
) -> list[LevelResult]:
    results = []
    for concurrency in concurrency_levels:
        print(f"[bench] concurrency={concurrency} jobs_per_client={jobs_per_client} ...")
        level = await _run_level(base_url, concurrency, jobs_per_client, profiles)
        completed = sum(1 for j in level.jobs if j.status == "completed")
        print(
            f"[bench] concurrency={concurrency}: {completed}/{len(level.jobs)} completed "
            f"in {level.wall_seconds:.2f}s ({level.throughput_per_second:.2f} jobs/s)"
        )
        results.append(level)
    return results


def _serialise(results: list[LevelResult]) -> dict:
    return {
        "levels": [
            {
                "concurrency": lvl.concurrency,
                "wall_seconds": lvl.wall_seconds,
                "jobs": [asdict(j) for j in lvl.jobs],
            }
            for lvl in results
        ]
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--out", default="bench/results/latest.json")
    parser.add_argument(
        "--concurrency",
        type=int,
        nargs="+",
        default=list(DEFAULT_CONCURRENCY_LEVELS),
        help="Concurrency levels to ramp through, e.g. --concurrency 2 5 10",
    )
    parser.add_argument("--jobs-per-client", type=int, default=DEFAULT_JOBS_PER_CLIENT)
    args = parser.parse_args()

    results = asyncio.run(
        run(args.base_url, tuple(args.concurrency), args.jobs_per_client, DEFAULT_PROFILES)
    )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(_serialise(results), indent=2), encoding="utf-8")
    print(f"[bench] wrote {out_path}")


if __name__ == "__main__":
    main()
