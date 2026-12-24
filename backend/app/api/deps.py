"""FastAPI dependencies and shared request helpers.

Everything request-scoped lives here: the database session, the source registry, the
translation client, the disk caches and the (optional) local profile.

Anonymous access is first class (``docs/API.md`` section 0): when no bearer token is
present, library endpoints operate on a single shared ``u_local`` profile, which is
exactly what a self-hosted single-user deployment wants. Send a token from
``POST /auth/local`` to get your own profile.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated

import httpx
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import UnauthorizedError
from app.core.tokens import TokenError, hash_device_id, verify_token
from app.db.models import Bookmark, Download, HistoryEntry, Profile
from app.db.session import Database
from app.services.cache import AdapterPayloadCache, DiskCache, TranslationCacheStore
from app.services.translator_client import TranslatorClient
from app.sources.registry import SourceRegistry

#: Profile used for anonymous (token-less) requests.
ANONYMOUS_PROFILE_ID = "u_local"

bearer_scheme = HTTPBearer(auto_error=False, description="Optional local token")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a request-scoped session; commit on success, rollback on error."""
    database: Database = request.app.state.database
    session = database.session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


def get_database(request: Request) -> Database:
    """The application's :class:`~app.db.session.Database` holder."""
    return request.app.state.database


def get_source_registry(request: Request) -> SourceRegistry:
    """The process-wide source registry."""
    return request.app.state.registry


def get_translator(request: Request) -> TranslatorClient:
    """The translation worker client."""
    return request.app.state.translator


def get_http_client(request: Request) -> httpx.AsyncClient:
    """Shared outbound HTTP client (image proxy, adapters without their own)."""
    return request.app.state.http_client


def get_image_cache(request: Request) -> DiskCache:
    """On-disk cache for proxied images."""
    return request.app.state.image_cache


def get_translation_disk_cache(request: Request) -> DiskCache:
    """On-disk cache for translated page PNGs."""
    return request.app.state.translation_cache


def get_translation_store(
    session: AsyncSession = Depends(get_session),
    disk: DiskCache = Depends(get_translation_disk_cache),
) -> TranslationCacheStore:
    """Database index over the translated pages on disk."""
    return TranslationCacheStore(session, disk)


def get_payload_cache(
    request: Request, session: AsyncSession = Depends(get_session)
) -> AdapterPayloadCache:
    """Adapter payload cache honouring ``MANGAFLOW_CHAPTER_CACHE_TTL_SECONDS``."""
    settings: Settings = request.app.state.settings
    return AdapterPayloadCache(session, ttl_seconds=settings.chapter_cache_ttl_seconds)


async def get_or_create_anonymous_profile(session: AsyncSession) -> Profile:
    """Return (creating once) the shared anonymous profile."""
    profile = await session.get(Profile, ANONYMOUS_PROFILE_ID)
    if profile is not None:
        return profile
    profile = Profile(id=ANONYMOUS_PROFILE_ID, device_hash=None, nickname="Reader")
    session.add(profile)
    try:
        await session.flush()
    except IntegrityError:  # pragma: no cover - concurrent first request
        await session.rollback()
        profile = await session.get(Profile, ANONYMOUS_PROFILE_ID)
        if profile is None:
            raise
    return profile


async def get_current_profile(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Profile | None:
    """Resolve the bearer token into a profile, or ``None`` when anonymous."""
    if credentials is None or not credentials.credentials:
        return None
    try:
        claims = verify_token(credentials.credentials, settings.secret_key)
    except TokenError as exc:
        raise UnauthorizedError("Invalid or expired token") from exc
    profile = await session.get(Profile, claims.subject)
    if profile is None:
        raise UnauthorizedError("Unknown profile for this token")
    return profile


async def get_active_profile(
    profile: Profile | None = Depends(get_current_profile),
    session: AsyncSession = Depends(get_session),
) -> Profile:
    """The profile for this request: the token's profile or the anonymous one."""
    if profile is not None:
        return profile
    return await get_or_create_anonymous_profile(session)


async def require_profile(
    profile: Profile | None = Depends(get_current_profile),
) -> Profile:
    """Require a bearer token (``GET /auth/me``)."""
    if profile is None:
        raise UnauthorizedError("A local bearer token is required")
    return profile


def profile_device_hash(device_id: str) -> str:
    """Hash a client device id before it ever reaches the database or a log."""
    return hash_device_id(device_id)


@dataclass
class ChapterFlags:
    """Per-profile state attached to chapters in title/chapter responses."""

    bookmarked: set[str] = field(default_factory=set)
    downloaded: set[str] = field(default_factory=set)
    current_chapter_id: str | None = None
    progress: float | None = None

    def is_read(self, chapter_id: str) -> bool:
        """True when the chapter is the last one read for this title."""
        return bool(self.current_chapter_id) and self.current_chapter_id == chapter_id


async def load_chapter_flags(
    session: AsyncSession,
    profile: Profile,
    *,
    title_id: str | None,
    chapter_ids: list[str],
) -> ChapterFlags:
    """Load bookmark/download/read flags for a batch of chapters."""
    flags = ChapterFlags()
    if chapter_ids:
        flags.bookmarked = set(
            (
                await session.scalars(
                    select(Bookmark.chapter_id).where(
                        Bookmark.profile_id == profile.id,
                        Bookmark.chapter_id.in_(chapter_ids),
                    )
                )
            ).all()
        )
        flags.downloaded = set(
            (
                await session.scalars(
                    select(Download.chapter_id).where(
                        Download.profile_id == profile.id,
                        Download.chapter_id.in_(chapter_ids),
                    )
                )
            ).all()
        )
    if title_id:
        history = await session.scalar(
            select(HistoryEntry).where(
                HistoryEntry.profile_id == profile.id,
                HistoryEntry.title_id == title_id,
            )
        )
        if history is not None:
            flags.current_chapter_id = history.chapter_id
            flags.progress = history.progress
    return flags


SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
DatabaseDep = Annotated[Database, Depends(get_database)]
RegistryDep = Annotated[SourceRegistry, Depends(get_source_registry)]
TranslatorDep = Annotated[TranslatorClient, Depends(get_translator)]
HttpClientDep = Annotated[httpx.AsyncClient, Depends(get_http_client)]
ImageCacheDep = Annotated[DiskCache, Depends(get_image_cache)]
TranslationStoreDep = Annotated[TranslationCacheStore, Depends(get_translation_store)]
PayloadCacheDep = Annotated[AdapterPayloadCache, Depends(get_payload_cache)]
ActiveProfileDep = Annotated[Profile, Depends(get_active_profile)]
CurrentProfileDep = Annotated[Profile | None, Depends(get_current_profile)]
RequiredProfileDep = Annotated[Profile, Depends(require_profile)]
