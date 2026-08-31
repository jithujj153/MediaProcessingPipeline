"""The shape every processing handler returns, regardless of media type."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Derivative:
    variant: str
    content: bytes
    content_type: str
    width: int | None = None
    height: int | None = None
