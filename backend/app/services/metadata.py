"""Genre dictionary and normalization helpers shared by adapters and schemas.

Adapters return raw upstream strings; everything that reaches a client goes through
the ``normalize_*`` helpers so the Flutter filters and chips keep working regardless
of which source produced the data.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

from app.core.config import APP_DIR
from app.core.logging import get_logger

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.schemas.common import Genre

logger = get_logger("metadata")

GENRES_PATH = APP_DIR / "data" / "genres.json"

ContentType = Literal["manga", "manhwa", "manhua"]
TitleStatus = Literal["ongoing", "completed", "hiatus", "dropped", "unknown"]

CONTENT_TYPES: tuple[str, ...] = ("manga", "manhwa", "manhua")
STATUSES: tuple[str, ...] = ("ongoing", "completed", "hiatus", "dropped", "unknown")
SORTS: tuple[str, ...] = ("popular", "latest", "rating", "title", "chapters")

_STATUS_ALIASES: dict[str, str] = {
    "ongoing": "ongoing",
    "releasing": "ongoing",
    "current": "ongoing",
    "publishing": "ongoing",
    "in progress": "ongoing",
    "completed": "completed",
    "complete": "completed",
    "finished": "completed",
    "done": "completed",
    "hiatus": "hiatus",
    "on hiatus": "hiatus",
    "paused": "hiatus",
    "dropped": "dropped",
    "cancelled": "dropped",
    "canceled": "dropped",
    "discontinued": "dropped",
    "abandoned": "dropped",
    "unknown": "unknown",
    "": "unknown",
}

_MANHWA_LANGUAGES = {"ko", "kr", "korean"}
_MANHUA_LANGUAGES = {"zh", "zh-hk", "zh-tw", "cn", "chinese"}


@lru_cache(maxsize=1)
def load_genres() -> tuple[dict[str, str], ...]:
    """Load ``app/data/genres.json`` once (immutable tuple of dicts)."""
    try:
        raw = json.loads(GENRES_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:  # pragma: no cover - shipped file
        logger.warning("could not load genre dictionary: %s", exc)
        return ()
    items: list[dict[str, str]] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        genre_id = str(entry.get("id", "")).strip()
        if not genre_id:
            continue
        items.append(
            {
                "id": genre_id,
                "name": str(entry.get("name") or genre_id.title()),
                "name_ru": str(entry.get("name_ru") or entry.get("name") or genre_id.title()),
            }
        )
    return tuple(items)


def list_genres() -> list[Genre]:
    """Return the genre dictionary as :class:`~app.schemas.common.Genre` models."""
    from app.schemas.common import Genre

    return [Genre(**entry) for entry in load_genres()]


def genre_ids() -> list[str]:
    """All known genre ids, in dictionary order."""
    return [entry["id"] for entry in load_genres()]


def genre_name(genre_id: str, lang: str = "en") -> str | None:
    """Localized display name for a genre id (``None`` when unknown)."""
    key = "name_ru" if lang.lower().startswith("ru") else "name"
    for entry in load_genres():
        if entry["id"] == genre_id:
            return entry.get(key) or entry["name"]
    return None


def normalize_genre_slug(value: str | None) -> str:
    """Normalize an upstream tag name to a dictionary slug (``Sci-Fi`` -> ``sci-fi``)."""
    if not value:
        return ""
    slug = value.strip().lower().replace("_", "-")
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    return slug.strip("-")


def match_genre(value: str | None) -> str | None:
    """Map an upstream genre/tag name to a known genre id, when possible."""
    slug = normalize_genre_slug(value)
    if not slug:
        return None
    known = set(genre_ids())
    if slug in known:
        return slug
    aliases = {
        "sci-fi": "sci-fi",
        "science-fiction": "sci-fi",
        "slice-of-life": "slice-of-life",
        "school-life": "school-life",
        "martial-arts": "martial-arts",
        "gender-bender": "gender-bender",
        "shounen-ai": "shounen",
        "boys-love": "shounen",
    }
    candidate = aliases.get(slug, slug)
    return candidate if candidate in known else None


def normalize_status(raw: Any) -> str:
    """Map any upstream status string onto the API enum."""
    if raw is None:
        return "unknown"
    text = str(raw).strip().lower().replace("-", " ").replace("_", " ")
    text = re.sub(r"\s+", " ", text)
    return _STATUS_ALIASES.get(text, "unknown")


def normalize_type(raw: Any, original_language: str | None = None) -> str:
    """Map format/country hints onto ``manga`` | ``manhwa`` | ``manhua``."""
    text = str(raw or "").strip().lower()
    if text in CONTENT_TYPES:
        return text
    if text in {"manhwa", "webtoon", "korean"}:
        return "manhwa"
    if text in {"manhua", "chinese"}:
        return "manhua"
    lang = (original_language or "").strip().lower()
    if lang in _MANHWA_LANGUAGES:
        return "manhwa"
    if lang in _MANHUA_LANGUAGES:
        return "manhua"
    return "manga"


def normalize_language(raw: Any) -> str | None:
    """Normalize a language code (``en-US`` -> ``en``); ``None`` when unknown."""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    return text.split("-")[0] if len(text) > 2 else text


def parse_csv(value: str | None) -> list[str]:
    """Parse a comma separated query parameter into a de-duplicated list."""
    if not value:
        return []
    seen: dict[str, None] = {}
    for chunk in value.split(","):
        item = chunk.strip()
        if item:
            seen.setdefault(item, None)
    return list(seen)


def clamp_page(page: int | None, page_size: int | None) -> tuple[int, int]:
    """Clamp pagination into the contract range (1-based, 1..100, default 24)."""
    safe_page = max(1, int(page or 1))
    safe_size = int(page_size or 24)
    safe_size = max(1, min(100, safe_size))
    return safe_page, safe_size


def coerce_year(raw: Any) -> int | None:
    """Best-effort integer year (``None`` when unknown/out of range)."""
    if raw is None or raw == "":
        return None
    try:
        year = int(str(raw)[:4])
    except (TypeError, ValueError):
        return None
    return year if 1900 <= year <= 2200 else None


def coerce_float(raw: Any) -> float | None:
    """Best-effort float (``None`` when unknown)."""
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def parse_chapter_number(raw: Any) -> float | None:
    """Parse a chapter number, tolerating strings such as ``"12.5"`` or ``"Ch. 3"``."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, int | float):
        return float(raw)
    match = re.search(r"-?\d+(?:\.\d+)?", str(raw))
    return float(match.group(0)) if match else None


def unique_preserving_order(values: Iterable[str]) -> list[str]:
    """De-duplicate while keeping the first occurrence order."""
    seen: dict[str, None] = {}
    for value in values:
        if value:
            seen.setdefault(value, None)
    return list(seen)
