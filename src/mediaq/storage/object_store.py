"""MinIO / S3 client wrapper.

Uploads go directly client -> MinIO via a presigned PUT URL wherever
possible (api/routes/uploads.py, Phase 5) rather than proxying file bytes
through the FastAPI process — proxying large uploads through your own
API server burns its memory/bandwidth for no benefit and doesn't scale.
A proxy-upload path is kept too (for the dashboard demo, where a presigned
flow would need more frontend plumbing than the payoff justifies for a
portfolio project), but presigned is the default and the one used by
the CLI/bench tooling.
"""

from __future__ import annotations

import io

import boto3
from botocore.client import Config as BotoConfig

from mediaq.config import Settings


def create_s3_client(settings: Settings):
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
        config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


class ObjectStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = create_s3_client(settings)
        self.bucket = settings.s3_bucket

    def ensure_bucket(self) -> None:
        existing = {b["Name"] for b in self.client.list_buckets().get("Buckets", [])}
        if self.bucket not in existing:
            self.client.create_bucket(Bucket=self.bucket)

    def upload_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def download_bytes(self, key: str) -> bytes:
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        return response["Body"].read()

    def download_fileobj(self, key: str) -> io.BytesIO:
        buf = io.BytesIO()
        self.client.download_fileobj(self.bucket, key, buf)
        buf.seek(0)
        return buf

    def object_exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except self.client.exceptions.ClientError:
            return False

    def presigned_put_url(self, key: str, content_type: str, expires_seconds: int = 900) -> str:
        return self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=expires_seconds,
        )

    def presigned_get_url(self, key: str, expires_seconds: int = 900) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=expires_seconds,
        )

    def public_url(self, key: str) -> str:
        """For objects served from a publicly-readable prefix (derived/ is
        set to anonymous-download by minio-init in docker-compose), a
        plain URL is simpler than a presigned one and doesn't expire."""
        base = self.settings.s3_public_endpoint_url.rstrip("/")
        return f"{base}/{self.bucket}/{key}"
