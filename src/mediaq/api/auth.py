"""API key -> user -> tier resolution.

This is what closes one of the plan's "Missing entirely" gaps: without it,
a client's upload request could set `tier=critical` directly and the whole
priority story collapses (everyone just claims critical). Instead, the tier
a job is enqueued at is *always* looked up server-side from the caller's
API key — the client only chooses which key to send, never the tier it
maps to.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Request
from fastapi.security import APIKeyHeader

from mediaq.config import Settings
from mediaq.errors import InvalidApiKeyError
from mediaq.queue.models import Tier

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    user_id: str
    tier: Tier


def resolve_api_key(settings: Settings, api_key: str | None) -> AuthenticatedUser:
    if not api_key:
        raise InvalidApiKeyError("missing X-API-Key header")
    entry = settings.api_keys.get(api_key)
    if entry is None:
        raise InvalidApiKeyError("unrecognised API key")
    try:
        tier = Tier(entry["tier"])
    except (KeyError, ValueError) as e:
        raise InvalidApiKeyError(f"API key configured with invalid tier: {e}") from e
    return AuthenticatedUser(user_id=entry["user_id"], tier=tier)


def get_current_user(
    request: Request, api_key: str | None = Depends(_api_key_header)
) -> AuthenticatedUser:
    settings: Settings = request.app.state.settings
    return resolve_api_key(settings, api_key)
