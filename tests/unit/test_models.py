from mediaq.queue.models import JobEnvelope, JobStatus, JobType, Tier


def test_envelope_round_trips_through_hash_fields():
    envelope = JobEnvelope(
        job_id="job_1",
        job_type=JobType.THUMBNAIL,
        tier=Tier.CRITICAL,
        payload={"storage_key": "originals/job_1/photo.jpg", "width": 256},
        status=JobStatus.QUEUED,
        attempt=0,
        max_attempts=5,
        trace_id="trc_1",
        created_at_ms=1000,
        updated_at_ms=1000,
    )

    fields = envelope.to_hash_fields()
    assert fields["job_type"] == "thumbnail"
    assert fields["tier"] == "critical"
    assert isinstance(fields["payload"], str)  # must be JSON-serialised, not a dict

    restored = JobEnvelope.from_hash(fields)
    assert restored == envelope


def test_missing_optional_fields_default_sensibly():
    fields = {
        "job_id": "job_2",
        "job_type": "resize",
        "tier": "bulk",
    }
    restored = JobEnvelope.from_hash(fields)
    assert restored.status == JobStatus.QUEUED
    assert restored.attempt == 0
    assert restored.payload == {}
    assert restored.claim_token == ""
