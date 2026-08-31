"""Phase 5 integration test: the FastAPI app against the project's own
docker-compose stack (real Redis + Postgres + MinIO), the same pattern
test_worker_child.py already uses — this exercises the exact HTTP surface
a real client hits, including the outbox-lite enqueue sequence, auth, and
ownership checks.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from mediaq.api.app import create_app
from mediaq.config import Settings
from mediaq.db.engine import get_engine

pytestmark = pytest.mark.integration

FREE_KEY = "demo-free-key"
PREMIUM_KEY = "demo-premium-key"
API_KEYS_JSON = (
    '{"demo-free-key": {"user_id": "api-test-free", "tier": "standard"}, '
    '"demo-premium-key": {"user_id": "api-test-premium", "tier": "critical"}}'
)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        redis_key_prefix="apitestq",
        s3_bucket="mediaq",
        api_keys_json=API_KEYS_JSON,
        enable_chaos_endpoint=True,
    )


@pytest.fixture(autouse=True)
def _clean_db(settings):
    engine = get_engine(settings)
    with engine.connect() as conn:
        conn.execute(text("DELETE FROM media_files"))
        conn.execute(text("DELETE FROM jobs"))
        conn.execute(text("DELETE FROM users"))
        conn.commit()


@pytest.fixture
def client(settings) -> TestClient:
    app = create_app(settings)
    with TestClient(app) as test_client:
        test_client.app.state.queue_client.redis.flushall()
        yield test_client


def test_health_endpoints(client: TestClient):
    assert client.get("/health/live").json() == {"status": "ok"}
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"redis": True, "postgres": True}


def test_metrics_endpoint_is_unauthenticated_and_exposes_state_gauges(client: TestClient):
    # Deliberately no X-API-Key here — see routes/metrics.py's docstring
    # on why Prometheus scraping is excluded from application auth.
    resp = client.get("/metrics")
    assert resp.status_code == 200
    body = resp.text
    assert "mediaq_queue_depth" in body
    assert "mediaq_inflight_jobs" in body
    assert "mediaq_live_workers" in body


def test_admin_routes_require_a_valid_api_key(client: TestClient):
    assert client.get("/admin/snapshot").status_code == 401
    assert client.get("/admin/snapshot", headers={"X-API-Key": "not-a-real-key"}).status_code == 401
    ok = client.get("/admin/snapshot", headers={"X-API-Key": PREMIUM_KEY})
    assert ok.status_code == 200
    assert ok.json()["queue_depths"] == {"critical": 0, "standard": 0, "bulk": 0}


def test_presign_upload_enqueues_at_the_callers_tier_not_a_client_supplied_one(client: TestClient):
    resp = client.post(
        "/uploads/presign",
        headers={"X-API-Key": FREE_KEY},
        json={
            "filename": "cat.jpg",
            "content_type": "image/jpeg",
            "job_type": "thumbnail",
            "tier": "critical",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    # The request body has no `tier` field on the schema at all — even if a
    # client stuffs one into the JSON, PresignUploadRequest silently drops
    # unknown fields, and the API key (standard tier) is what actually wins.
    assert body["tier"] == "standard"
    assert "X-Amz-Signature" in body["upload_url"]

    job_id = body["job_id"]
    admin_snapshot = client.get("/admin/snapshot", headers={"X-API-Key": PREMIUM_KEY}).json()
    assert admin_snapshot["queue_depths"]["standard"] == 1

    status_resp = client.get(f"/jobs/{job_id}", headers={"X-API-Key": FREE_KEY})
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "queued"
    assert status_resp.json()["tier"] == "standard"


def test_job_status_is_only_visible_to_its_owner(client: TestClient):
    resp = client.post(
        "/uploads/presign",
        headers={"X-API-Key": FREE_KEY},
        json={"filename": "cat.jpg", "content_type": "image/jpeg"},
    )
    job_id = resp.json()["job_id"]

    assert client.get(f"/jobs/{job_id}", headers={"X-API-Key": PREMIUM_KEY}).status_code == 403
    assert client.get("/jobs/does-not-exist", headers={"X-API-Key": FREE_KEY}).status_code == 404


def test_proxy_upload_stores_bytes_directly(client: TestClient):
    resp = client.post(
        "/uploads/proxy",
        headers={"X-API-Key": PREMIUM_KEY},
        files={"file": ("photo.jpg", b"not-really-a-jpeg-but-bytes-are-bytes", "image/jpeg")},
        data={"job_type": "thumbnail"},
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    status_resp = client.get(f"/jobs/{job_id}", headers={"X-API-Key": PREMIUM_KEY})
    assert status_resp.json()["tier"] == "critical"


def test_dlq_list_and_replay_roundtrip(client: TestClient):
    resp = client.post(
        "/uploads/presign",
        headers={"X-API-Key": PREMIUM_KEY},
        json={"filename": "cat.jpg", "content_type": "image/jpeg"},
    )
    job_id = resp.json()["job_id"]

    queue_client = client.app.state.queue_client
    claimed = queue_client.claim("dlq-test-worker", block_seconds=1)
    assert claimed is not None and claimed.job_id == job_id
    outcome = queue_client.dead_letter(
        job_id, claimed.claim_token, "manually dead-lettered for the test"
    )
    assert outcome == "dead_lettered"

    dlq = client.get("/admin/dlq", headers={"X-API-Key": PREMIUM_KEY}).json()
    assert any(e["job_id"] == job_id for e in dlq)

    replay = client.post(f"/admin/dlq/{job_id}/replay", headers={"X-API-Key": PREMIUM_KEY})
    assert replay.status_code == 200
    assert replay.json()["outcome"] == "replayed"

    assert (
        client.post(
            "/admin/dlq/does-not-exist/replay", headers={"X-API-Key": PREMIUM_KEY}
        ).status_code
        == 404
    )


def test_chaos_endpoint_simulates_a_crash_via_the_reaper_path(client: TestClient):
    resp = client.post("/chaos/simulate-worker-crash", headers={"X-API-Key": PREMIUM_KEY})
    assert resp.status_code == 200
    assert resp.json() == {"job_id": None, "reap_outcome": None}  # nothing in flight yet

    upload = client.post(
        "/uploads/presign",
        headers={"X-API-Key": PREMIUM_KEY},
        json={"filename": "cat.jpg", "content_type": "image/jpeg"},
    )
    job_id = upload.json()["job_id"]

    queue_client = client.app.state.queue_client
    claimed = queue_client.claim("chaos-test-worker", block_seconds=1)
    assert claimed is not None and claimed.job_id == job_id

    resp = client.post("/chaos/simulate-worker-crash", headers={"X-API-Key": PREMIUM_KEY})
    body = resp.json()
    assert body["job_id"] == job_id
    assert body["reap_outcome"] == "retry_scheduled"
