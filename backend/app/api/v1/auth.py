"""Local profiles and tokens (``docs/API.md`` section 7)."""

from __future__ import annotations

import logging
import secrets

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import RequiredProfileDep, SessionDep, SettingsDep
from app.core.tokens import create_token
from app.db.models import Profile
from app.schemas.auth import LocalAuthRequest, TokenResponse
from app.schemas.auth import Profile as ProfileSchema
from app.schemas.common import iso_z

logger = logging.getLogger("mangaflow.api.auth")

router = APIRouter(tags=["auth"])


def to_profile_schema(profile: Profile) -> ProfileSchema:
    """Convert a profile row into the public wire model."""
    return ProfileSchema(
        id=profile.id,
        nickname=profile.nickname,
        created_at=iso_z(profile.created_at),
    )


@router.post("/auth/local", response_model=TokenResponse, summary="Register or fetch a profile")
async def local_auth(
    payload: LocalAuthRequest, session: SessionDep, settings: SettingsDep
) -> TokenResponse:
    """Create (or reuse) the profile for a ``device_id`` and return a signed token.

    No password, no email, no PII: the device id is stored only as a truncated
    SHA-256 digest and the token is an HMAC-signed opaque string.
    """
    from app.api.deps import profile_device_hash

    device_hash = profile_device_hash(payload.device_id)
    profile = await session.scalar(
        select(Profile).where(Profile.device_hash == device_hash)
    )
    if profile is None:
        profile = Profile(
            id=f"u_{secrets.token_hex(6)}",
            device_hash=device_hash,
            nickname=(payload.nickname or "Reader"),
        )
        session.add(profile)
        try:
            await session.flush()
        except IntegrityError:  # pragma: no cover - two devices racing
            await session.rollback()
            profile = await session.scalar(
                select(Profile).where(Profile.device_hash == device_hash)
            )
            if profile is None:
                raise
    elif payload.nickname and payload.nickname != profile.nickname:
        profile.nickname = payload.nickname
    token = create_token(
        profile.id,
        settings.secret_key,
        ttl_seconds=settings.token_ttl_seconds,
        device=payload.device_id,
    )
    return TokenResponse(token=token, profile=to_profile_schema(profile))


@router.get("/auth/me", response_model=ProfileSchema, summary="Current profile")
async def me(profile: RequiredProfileDep) -> ProfileSchema:
    """Return the profile behind the bearer token (``401`` when missing/invalid)."""
    return to_profile_schema(profile)
