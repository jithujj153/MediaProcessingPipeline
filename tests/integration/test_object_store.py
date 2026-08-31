"""Phase 3 integration test: the ObjectStore wrapper against a real MinIO
container — presigned URLs, upload/download round trips, and the
deterministic-key overwrite behaviour that makes reprocessing safe.
"""

from __future__ import annotations

import httpx
import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.waiting_utils import wait_for_logs

from mediaq.config import Settings
from mediaq.storage.keys import derived_key, original_key
from mediaq.storage.object_store import ObjectStore

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def minio_container():
    container = (
        DockerContainer("minio/minio:latest")
        .with_command("server /data")
        .with_env("MINIO_ROOT_USER", "mediaq")
        .with_env("MINIO_ROOT_PASSWORD", "mediaq123456")
        .with_exposed_ports(9000)
    )
    with container as c:
        wait_for_logs(c, "API:", timeout=30)
        yield c


@pytest.fixture
def object_store(minio_container) -> ObjectStore:
    host = minio_container.get_container_host_ip()
    port = minio_container.get_exposed_port(9000)
    settings = Settings(
        _env_file=None,
        s3_endpoint_url=f"http://{host}:{port}",
        s3_public_endpoint_url=f"http://{host}:{port}",
        s3_access_key="mediaq",
        s3_secret_key="mediaq123456",
        s3_bucket="mediaq-test",
    )
    store = ObjectStore(settings)
    store.ensure_bucket()
    return store


def test_upload_download_round_trip(object_store):
    job_id = "job_test_1"
    key = original_key(job_id, "photo.jpg")
    object_store.upload_bytes(key, b"original-bytes", "image/jpeg")

    assert object_store.object_exists(key) is True
    assert object_store.download_bytes(key) == b"original-bytes"


def test_derivative_key_is_deterministic_and_reprocessing_overwrites(object_store):
    job_id = "job_test_2"
    key = derived_key(job_id, "thumbnail", "jpg")

    object_store.upload_bytes(key, b"first-attempt-thumbnail", "image/jpeg")
    assert object_store.download_bytes(key) == b"first-attempt-thumbnail"

    # a retry/replay reprocessing the same job overwrites the same key —
    # no duplicate objects accumulate
    object_store.upload_bytes(key, b"second-attempt-thumbnail", "image/jpeg")
    assert object_store.download_bytes(key) == b"second-attempt-thumbnail"


def test_presigned_put_url_actually_accepts_an_upload(object_store):
    key = original_key("job_test_3", "via_presigned.jpg")
    url = object_store.presigned_put_url(key, "image/jpeg", expires_seconds=60)

    response = httpx.put(
        url, content=b"uploaded-via-presigned-url", headers={"Content-Type": "image/jpeg"}
    )
    assert response.status_code == 200
    assert object_store.download_bytes(key) == b"uploaded-via-presigned-url"


def test_presigned_get_url_actually_returns_the_object(object_store):
    key = original_key("job_test_4", "via_presigned_get.jpg")
    object_store.upload_bytes(key, b"gettable-bytes", "image/jpeg")

    url = object_store.presigned_get_url(key, expires_seconds=60)
    response = httpx.get(url)
    assert response.status_code == 200
    assert response.content == b"gettable-bytes"
