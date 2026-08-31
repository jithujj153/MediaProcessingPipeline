"""Phase 4 unit tests: Pillow handlers, in isolation from Redis/DB/S3.
Handlers only take bytes in, bytes out — this is the whole point of
processing/registry.py's design.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from mediaq.errors import UnsafeMediaError
from mediaq.processing.images import MAX_PIXELS, handle_resize, handle_thumbnail
from mediaq.queue.models import ClaimedJob, JobType, Tier


def _make_jpeg_bytes(width: int, height: int, color=(200, 50, 50)) -> bytes:
    image = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    image.save(buf, format="JPEG")
    return buf.getvalue()


def _claimed_job(payload: dict | None = None) -> ClaimedJob:
    return ClaimedJob(
        job_id="job_test",
        job_type=JobType.THUMBNAIL,
        tier=Tier.CRITICAL,
        payload=payload or {},
        attempt=1,
        max_attempts=5,
        claim_token="tok",
        trace_id="trc",
        schema_version=1,
    )


def test_thumbnail_preserves_aspect_ratio_and_caps_dimensions():
    original = _make_jpeg_bytes(1600, 800)  # 2:1 landscape
    derivatives = handle_thumbnail(_claimed_job(), original)

    assert len(derivatives) == 1
    thumb = derivatives[0]
    assert thumb.variant == "thumbnail"
    assert thumb.content_type == "image/jpeg"
    assert thumb.width <= 256
    assert thumb.height <= 256
    # aspect ratio roughly preserved (2:1)
    assert abs(thumb.width / thumb.height - 2.0) < 0.1

    # the returned bytes really are a valid, correctly-sized JPEG
    round_tripped = Image.open(io.BytesIO(thumb.content))
    assert round_tripped.size == (thumb.width, thumb.height)


def test_resize_produces_requested_widths_without_upscaling():
    original = _make_jpeg_bytes(1000, 500)
    job = _claimed_job(payload={"widths": [480, 720, 2000]})  # 2000 > original width
    derivatives = handle_resize(job, original)

    variants = {d.variant for d in derivatives}
    assert variants == {"480w", "720w"}  # 2000w skipped — would upscale
    for d in derivatives:
        assert d.width < 1000
        image = Image.open(io.BytesIO(d.content))
        assert image.size == (d.width, d.height)


def test_resize_falls_back_to_original_size_when_all_widths_would_upscale():
    original = _make_jpeg_bytes(300, 200)
    job = _claimed_job(payload={"widths": [480, 720]})
    derivatives = handle_resize(job, original)

    assert len(derivatives) == 1
    assert derivatives[0].variant == "original_size"
    assert derivatives[0].width == 300


def test_decompression_bomb_is_rejected_before_decode():
    # A declared-huge-but-cheap-to-construct image: Pillow's own Image.new
    # would actually allocate the buffer, so instead we build a JPEG with
    # an enormous declared size via a real (if extreme) image — still well
    # within test runtime, and enough to exceed MAX_PIXELS.
    huge_side = 10_000  # 10000x10000 = 100,000,000 pixels > MAX_PIXELS
    assert huge_side * huge_side > MAX_PIXELS
    original = _make_jpeg_bytes(huge_side, huge_side, color=(0, 0, 0))

    with pytest.raises(UnsafeMediaError):
        handle_thumbnail(_claimed_job(), original)


def test_exif_orientation_is_corrected_before_resizing():
    """A portrait photo stored sideways with an EXIF orientation tag
    should come out portrait-oriented after processing, not sideways."""
    from PIL import Image as PILImage

    image = PILImage.new("RGB", (200, 100), (10, 200, 10))  # landscape as stored
    exif = image.getexif()
    exif[0x0112] = 6  # "Rotate 90 CW" — stored landscape is actually portrait
    buf = io.BytesIO()
    image.save(buf, format="JPEG", exif=exif)

    derivatives = handle_thumbnail(_claimed_job(), buf.getvalue())
    thumb = derivatives[0]
    # after correcting orientation, the "logical" image is portrait (100x200 pre-thumbnail)
    assert thumb.height >= thumb.width
