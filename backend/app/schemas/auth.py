"""Local profile / auth schemas (``docs/API.md`` section 7)."""

from __future__ import annotations

from pydantic import Field

from app.schemas.common import ApiModel


class LocalAuthRequest(ApiModel):
    """``POST /auth/local`` body: a device id plus an optional nickname."""

    device_id: str = Field(min_length=1, max_length=255)
    nickname: str | None = Field(default=None, max_length=120)


class Profile(ApiModel):
    """Public profile shape returned by ``/auth/local`` and ``/auth/me``."""

    id: str
    nickname: str | None = None
    created_at: str | None = None


class TokenResponse(ApiModel):
    """``POST /auth/local`` response."""

    token: str
    profile: Profile
