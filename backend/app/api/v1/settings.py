"""Client settings mirror (``docs/API.md`` section 10).

The client remains the source of truth; this endpoint only lets a second device on
the same backend pick up the same preferences.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SessionDep
from app.db.models import SettingRow
from app.schemas.common import ApiModel

router = APIRouter(tags=["settings"])

#: Single global row: settings are per backend, not per profile.
SETTINGS_KEY = "client_settings"


class ClientSettings(ApiModel):
    """Mirrored client preferences."""

    translation_target_lang: str = "ru"
    auto_translate: bool = True
    image_quality: Literal["low", "medium", "high", "original"] = "high"
    theme: Literal["dark", "light", "system"] = "dark"
    reader_mode: Literal["auto", "paged", "webtoon"] = "auto"


class ClientSettingsPatch(ApiModel):
    """Partial update body for ``PUT /settings``."""

    translation_target_lang: str | None = Field(default=None, max_length=16)
    auto_translate: bool | None = None
    image_quality: Literal["low", "medium", "high", "original"] | None = None
    theme: Literal["dark", "light", "system"] | None = None
    reader_mode: Literal["auto", "paged", "webtoon"] | None = None


async def _load(session: AsyncSession) -> ClientSettings:
    """Read the stored settings, merged over the defaults."""
    row = await session.get(SettingRow, SETTINGS_KEY)
    stored = dict(row.value or {}) if row is not None else {}
    return ClientSettings(**stored)


@router.get("/settings", response_model=ClientSettings, summary="Read mirrored settings")
async def get_settings_endpoint(session: SessionDep) -> ClientSettings:
    """Return the mirrored client preferences (defaults when never written)."""
    return await _load(session)


@router.put("/settings", response_model=ClientSettings, summary="Update mirrored settings")
async def update_settings(
    payload: ClientSettingsPatch, session: SessionDep
) -> ClientSettings:
    """Merge a partial body into the stored settings and return the full object."""
    current = await _load(session)
    updates = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    merged = ClientSettings(**{**current.model_dump(), **updates})
    row = await session.get(SettingRow, SETTINGS_KEY)
    if row is None:
        row = SettingRow(key=SETTINGS_KEY, value=merged.model_dump())
        session.add(row)
    else:
        row.value = merged.model_dump()
    await session.flush()
    return merged
