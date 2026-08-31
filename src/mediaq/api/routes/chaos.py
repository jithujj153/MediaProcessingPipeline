"""The chaos endpoint — env-gated, off by default in anything but a demo.

Registered only when `settings.enable_chaos_endpoint` is true (see
`app.py`), so it's impossible to expose in an environment that didn't
explicitly opt in.

Does not (and cannot) SIGKILL a real OS worker process: the API and
worker pool run as separate processes/containers with no visibility into
each other's process tables, by design (see worker/supervisor.py's own
docstring on why workers are independent processes at all). Instead this
exercises the exact same recovery code path — expire an in-flight job's
deadline, then reap it — that a real SIGKILL would trigger. The literal
OS-level version of this chaos scenario is
`tests/chaos/test_supervisor_recovery.py`, which really does SIGKILL a
worker child and asserts both supervisor respawn and reaper recovery.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from mediaq.api.auth import get_current_user
from mediaq.api.deps import get_queue_client
from mediaq.api.schemas import ChaosSimulateCrashResponse
from mediaq.queue.client import QueueClient

router = APIRouter(prefix="/chaos", tags=["chaos"], dependencies=[Depends(get_current_user)])


@router.post("/simulate-worker-crash", response_model=ChaosSimulateCrashResponse)
def simulate_worker_crash(
    queue_client: QueueClient = Depends(get_queue_client),
) -> ChaosSimulateCrashResponse:
    job_id = queue_client.force_expire_one_inflight_job()
    if job_id is None:
        return ChaosSimulateCrashResponse(job_id=None, reap_outcome=None)

    outcomes = queue_client.reap_expired()
    outcome = next((o.split(":", 1)[1] for o in outcomes if o.startswith(f"{job_id}:")), None)
    return ChaosSimulateCrashResponse(job_id=job_id, reap_outcome=outcome)
