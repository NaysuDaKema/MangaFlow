"""Pydantic request/response models.

Field names and shapes mirror ``docs/API.md`` -> "Translation worker API"
(port 8100) verbatim.  ``BlockModel`` emits the eight contract fields of a
translated block; extra internal block state (detected language, OCR backend,
...) never leaves the worker.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RENDER_MODE_VALUES = ("replace", "overlay")
INPAINT_MODE_VALUES = ("opencv", "lama", "diffusion", "overlay")


class BlockModel(BaseModel):
    """One detected + translated text block (contract shape)."""

    model_config = ConfigDict(extra="forbid")

    id: int
    bbox: list[int] = Field(description="[x, y, width, height] in original-image pixels")
    polygon: list[list[int]]
    source_text: str = ""
    translated_text: str = ""
    confidence: float = 0.0
    angle: float = 0.0
    font_size: int | None = None


class ModelsInfo(BaseModel):
    detector: bool
    ocr_ja: bool
    ocr_cjk: bool


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str
    device: str
    models: ModelsInfo
    engines: list[str]
    fonts: list[str]
    #: Additive v2 extension: summary of the last ``python -m worker.golden`` run
    #: (``None`` when the golden set has never been executed here).  The six
    #: keys above stay exactly as ``docs/API.md`` freezes them.
    golden: dict[str, Any] | None = None


class TranslatePageRequest(BaseModel):
    """JSON body of ``POST /translate-page``."""

    model_config = ConfigDict(extra="ignore")

    image_url: str | None = None
    image_base64: str | None = None
    source_lang: str = "auto"
    target_lang: str = "ru"
    engine: str | None = None
    render: bool = True
    force: bool = False
    ocr_only: bool = False
    #: Worker extension: ``replace`` (default) or ``overlay``.
    render_mode: Literal["replace", "overlay"] | None = None
    #: v2 (D-04): title glossary -- ``{"term": "перевод"}`` or a list of
    #: ``{"source": ..., "target": ..., "case_sensitive": bool}`` entries.
    glossary: Any = None
    #: v2 (D-04): free-form story context for LLM engines.
    context: str | None = None
    #: v2 (D-04): title id, keys the cross-page term memory.
    title_id: str | None = None
    #: v2 (D-06): inpainting backend for ``render_mode=replace``.
    inpaint_mode: Literal["opencv", "lama", "diffusion", "overlay"] | None = None

    @field_validator(
        "image_url",
        "image_base64",
        "engine",
        "render_mode",
        "inpaint_mode",
        "context",
        "title_id",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("source_lang", "target_lang", mode="before")
    @classmethod
    def _lower(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value


class TranslatePageResponse(BaseModel):
    """Response body of ``POST /translate-page``."""

    model_config = ConfigDict(extra="forbid")

    page_hash: str
    width: int
    height: int
    source_lang: str
    target_lang: str
    engine: str
    cached: bool
    elapsed_ms: int
    blocks: list[BlockModel]
    image_base64: str | None = None
    image_mime: str = "image/png"
    warnings: list[str] = Field(default_factory=list)

    def contract_dict(self, *, ocr_only: bool = False) -> dict[str, Any]:
        """Serialise exactly as documented (``image_base64`` omitted for ocr_only)."""
        data = self.model_dump()
        if ocr_only:
            data.pop("image_base64", None)
        return data


class TranslateTextRequest(BaseModel):
    """Body of ``POST /translate-text``."""

    model_config = ConfigDict(extra="ignore")

    texts: list[str] = Field(default_factory=list)
    source_lang: str = "auto"
    target_lang: str = "ru"
    engine: str | None = None
    #: v2 (D-04): same optional glossary/context/title fields as /translate-page.
    glossary: Any = None
    context: str | None = None
    title_id: str | None = None

    @field_validator("texts", mode="before")
    @classmethod
    def _coerce_texts(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, list | tuple):
            return ["" if item is None else str(item) for item in value]
        return value

    @field_validator("context", "title_id", mode="before")
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("source_lang", "target_lang", mode="before")
    @classmethod
    def _lower(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value


class TranslateTextResponse(BaseModel):
    """Response body of ``POST /translate-text``."""

    model_config = ConfigDict(extra="forbid")

    translations: list[str]
    engine: str
    cached: list[bool]


class CacheStatsResponse(BaseModel):
    """``GET /cache/stats`` (contract shape: entries + bytes)."""

    model_config = ConfigDict(extra="forbid")

    entries: int
    bytes: int


class CacheClearResponse(BaseModel):
    """``DELETE /cache``."""

    model_config = ConfigDict(extra="forbid")

    cleared: int


__all__ = [
    "RENDER_MODE_VALUES",
    "BlockModel",
    "CacheClearResponse",
    "CacheStatsResponse",
    "HealthResponse",
    "ModelsInfo",
    "TranslatePageRequest",
    "TranslatePageResponse",
    "TranslateTextRequest",
    "TranslateTextResponse",
]
