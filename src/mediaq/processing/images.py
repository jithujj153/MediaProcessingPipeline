"""Pillow-based image handlers: thumbnail and resize.

Two defensive details worth calling out because they're easy to skip and
only bite in production, not in a quick manual test:

1. EXIF orientation. Phones commonly store a photo "as captured" (often
   sideways) plus an EXIF orientation tag telling display software how to
   rotate it. Resizing without correcting orientation first bakes a wrong
   rotation permanently into every derivative — `ImageOps.exif_transpose`
   fixes this before any resize happens.

2. Decompression bombs. `Image.open()` only reads the header; the actual
   pixel buffer isn't allocated until `.load()` (or an operation that
   forces it). A tiny, crafted file can declare an enormous width*height
   and blow up memory the instant something forces a decode. Checking the
   declared dimensions *before* calling `.load()` means we refuse the file
   before ever allocating that buffer, rather than after.
"""

from __future__ import annotations

import io

from PIL import Image, ImageOps

from mediaq.errors import UnsafeMediaError
from mediaq.processing.registry import register
from mediaq.processing.result import Derivative
from mediaq.queue.models import ClaimedJob, JobType

MAX_PIXELS = 40_000_000  # ~40MP: comfortably above any normal photo, well below a bomb
THUMBNAIL_SIZE = (256, 256)
DEFAULT_RESIZE_WIDTHS = (480, 720)
JPEG_QUALITY = 85


def _open_guarded(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    width, height = image.size
    if width * height > MAX_PIXELS:
        raise UnsafeMediaError(
            f"image is {width}x{height} ({width * height:,} pixels), exceeding the "
            f"{MAX_PIXELS:,}-pixel safety limit — refusing to decode"
        )
    image.load()
    return ImageOps.exif_transpose(image) or image


def _to_jpeg_bytes(image: Image.Image, quality: int = JPEG_QUALITY) -> bytes:
    if image.mode not in ("RGB", "L"):
        # JPEG has no alpha channel; flatten RGBA/P/etc onto white first
        # rather than letting Pillow silently drop the alpha channel with
        # potentially surprising results (e.g. black backgrounds).
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image.convert("RGBA"), mask=image.convert("RGBA").split()[-1])
        image = background
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


@register(JobType.THUMBNAIL)
def handle_thumbnail(job: ClaimedJob, original_bytes: bytes) -> list[Derivative]:
    image = _open_guarded(original_bytes)
    # Image.thumbnail mutates in place and preserves aspect ratio, unlike
    # resize() which would distort non-square originals into a square.
    image.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
    content = _to_jpeg_bytes(image)
    return [
        Derivative(
            variant="thumbnail",
            content=content,
            content_type="image/jpeg",
            width=image.width,
            height=image.height,
        )
    ]


@register(JobType.RESIZE)
def handle_resize(job: ClaimedJob, original_bytes: bytes) -> list[Derivative]:
    image = _open_guarded(original_bytes)
    requested_widths = job.payload.get("widths") or list(DEFAULT_RESIZE_WIDTHS)

    derivatives: list[Derivative] = []
    for target_width in sorted(set(requested_widths)):
        if target_width >= image.width:
            continue  # never upscale — a derivative larger than the original is pointless
        target_height = round(image.height * (target_width / image.width))
        resized = image.resize((target_width, target_height), Image.Resampling.LANCZOS)
        content = _to_jpeg_bytes(resized)
        derivatives.append(
            Derivative(
                variant=f"{target_width}w",
                content=content,
                content_type="image/jpeg",
                width=target_width,
                height=target_height,
            )
        )

    if not derivatives:
        # Original was already smaller than every requested width — not an
        # error, just nothing to produce. Return the original dimensions
        # re-encoded so the job still has *something* to show for itself.
        content = _to_jpeg_bytes(image)
        derivatives.append(
            Derivative(
                variant="original_size",
                content=content,
                content_type="image/jpeg",
                width=image.width,
                height=image.height,
            )
        )

    return derivatives
