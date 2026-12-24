"""OPDS catalog export/import (D-08: catalog exchange, **not** progress sync).

Two flavours of the same data are produced from the canonical ``titles`` table:

* ``application/opds+json`` (OPDS 2.0) - ``GET /opds`` and ``GET /opds/search``;
* ``application/atom+xml;profile=opds-catalog`` (OPDS 1.2) - ``GET /opds/1.2``.

Import goes through :func:`import_catalog`: an OPDS 2.0 document is converted into
``RawTitle`` objects and fed through the regular dedup ingestion path, so an imported
catalog cannot bypass D-07. OPDS never carries reading progress, bookmarks or
conflicts - that is exactly why D-08 keeps it out of the sync path.
"""

from __future__ import annotations

import re
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import BadRequestError
from app.core.logging import get_logger
from app.core.timeutil import iso_ms, iso_seconds, utcnow
from app.db.models_v2 import Chapter, Title
from app.schemas.sync import OpdsEntry, OpdsFeed, OpdsLink
from app.services.dedup import upsert_title
from app.sources.models import RawTitle

logger = get_logger("opds")

#: Pseudo source id used for titles imported from a foreign OPDS catalog.
OPDS_SOURCE_ID = "opds"

#: MIME types of the two flavours.
OPDS_JSON_TYPE = "application/opds+json"
OPDS_ATOM_TYPE = "application/atom+xml;profile=opds-catalog;kind=acquisition"

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._~-]+")


def _publication_id(raw_id: str) -> str:
    """Make an upstream publication id safe for a native id."""
    cleaned = _SAFE_ID_RE.sub("-", str(raw_id or "").strip()).strip("-")
    return cleaned[:200] or "unknown"


def _entry_from_row(row: Title, chapters: list[Chapter], base_url: str) -> OpdsEntry:
    """Convert a ``titles`` row into an OPDS publication."""
    links = [
        OpdsLink(
            rel="http://opds-spec.org/acquisition/open-access",
            href=f"{base_url}/titles/{row.id}",
            type="application/json",
        )
    ]
    if row.cover_url:
        links.append(
            OpdsLink(rel="http://opds-spec.org/image", href=row.cover_url, type="image/jpeg")
        )
    if row.source_url:
        links.append(OpdsLink(rel="alternate", href=row.source_url, type="text/html"))
    return OpdsEntry(
        id=row.id,
        title=row.title,
        updated=iso_seconds(row.updated_at or row.fetched_at),
        authors=list(row.authors or []),
        language=row.original_language,
        cover_url=row.cover_url,
        description=row.description,
        links=links,
    )


async def build_catalog(
    session: AsyncSession,
    *,
    query: str | None = None,
    page: int = 1,
    page_size: int = 50,
    base_url: str = "/api/v1",
) -> OpdsFeed:
    """Build one OPDS 2.0 page from the canonical catalog."""
    page = max(1, page)
    page_size = max(1, min(200, page_size))
    statement = select(Title).where(Title.is_merged.is_(False))
    if query:
        needle = f"%{query.casefold()}%"
        statement = statement.where(
            or_(
                func.lower(Title.title).like(needle),
                func.lower(func.coalesce(Title.description, "")).like(needle),
            )
        )
    total = await session.scalar(
        select(func.count()).select_from(statement.subquery())
    )
    rows = list(
        (
            await session.scalars(
                statement.order_by(Title.updated_at.desc().nullslast())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
    )
    titles_ids = [row.id for row in rows]
    chapters_map: dict[str, list[Chapter]] = {}
    if titles_ids:
        chapter_rows = list(
            (
                await session.scalars(
                    select(Chapter).where(Chapter.title_id.in_(titles_ids))
                )
            ).all()
        )
        for chapter in chapter_rows:
            chapters_map.setdefault(chapter.title_id, []).append(chapter)

    publications = [
        _entry_from_row(row, chapters_map.get(row.id, []), base_url) for row in rows
    ]
    has_more = page * page_size < int(total or 0)
    next_href = (
        f"{base_url}/opds?page={page + 1}&page_size={page_size}"
        + (f"&q={query}" if query else "")
        if has_more
        else None
    )
    return OpdsFeed(
        metadata={
            "title": "MangaFlow catalog",
            "numberOfItems": len(publications),
            "itemsPerPage": page_size,
            "currentPage": page,
            "totalItems": int(total or 0),
            "updated": iso_ms(utcnow()),
        },
        links=[
            OpdsLink(rel="self", href=f"{base_url}/opds", type=OPDS_JSON_TYPE),
            OpdsLink(
                rel="alternate",
                href=f"{base_url}/opds/1.2",
                type=OPDS_ATOM_TYPE,
            ),
            OpdsLink(
                rel="search",
                href=f"{base_url}/opds/search?q={{searchTerms}}",
                type=OPDS_JSON_TYPE,
            ),
        ],
        publications=publications,
        next=next_href,
    )


def render_atom(feed: OpdsFeed, *, base_url: str = "/api/v1") -> str:
    """Render an :class:`OpdsFeed` as OPDS 1.2 (Atom XML)."""
    metadata = feed.metadata or {}
    updated = metadata.get("updated") or iso_ms(utcnow())
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:opds="http://opds-spec.org/2010/catalog">',
        f"  <id>{escape(f'{base_url}/opds/1.2')}</id>",
        f"  <title>{escape(str(metadata.get('title') or 'MangaFlow catalog'))}</title>",
        f"  <updated>{escape(str(updated))}</updated>",
        f"  <link rel=\"self\" href={quoteattr(f'{base_url}/opds/1.2')} "
        f"type={quoteattr(OPDS_ATOM_TYPE)}/>",
        f"  <link rel=\"start\" href={quoteattr(f'{base_url}/opds')} "
        f"type={quoteattr(OPDS_JSON_TYPE)}/>",
        f"  <link rel=\"search\" href={quoteattr(f'{base_url}/opds/search?q={{searchTerms}}')} "
        f'type="application/atom+xml"/>',
    ]
    if feed.next:
        lines.append(
            f"  <link rel=\"next\" href={quoteattr(str(feed.next))} "
            f"type={quoteattr(OPDS_ATOM_TYPE)}/>"
        )
    for entry in feed.publications:
        lines.append("  <entry>")
        lines.append(f"    <title>{escape(entry.title)}</title>")
        lines.append(f"    <id>{escape(entry.id)}</id>")
        lines.append(f"    <updated>{escape(entry.updated or str(updated))}</updated>")
        if entry.language:
            lines.append(f"    <dc:language>{escape(entry.language)}</dc:language>")
        for author in entry.authors or ["unknown"]:
            lines.append(f"    <author><name>{escape(author)}</name></author>")
        for link in entry.links:
            attributes = [f"rel={quoteattr(link.rel)}", f"href={quoteattr(link.href)}"]
            if link.type:
                attributes.append(f"type={quoteattr(link.type)}")
            lines.append(f"    <link {' '.join(attributes)}/>")
        if entry.description:
            lines.append(
                f"    <content type=\"text\">{escape(entry.description)}</content>"
            )
        lines.append("  </entry>")
    lines.append("</feed>")
    return "\n".join(lines) + "\n"


def raw_titles_from_opds(document: dict[str, Any]) -> list[RawTitle]:
    """Convert an OPDS 2.0 document into adapter titles (no I/O)."""
    publications = document.get("publications")
    if publications is None and isinstance(document.get("feed"), dict):
        publications = document["feed"].get("publications")
    if not isinstance(publications, list):
        raise BadRequestError("OPDS document has no 'publications' array")

    titles: list[RawTitle] = []
    for item in publications:
        if not isinstance(item, dict):
            continue
        name = str(item.get("title") or "").strip()
        if not name:
            continue
        native_id = _publication_id(str(item.get("id") or item.get("identifier") or name))
        authors: list[str] = []
        contributors = item.get("author") or item.get("authors") or []
        if isinstance(contributors, dict):
            contributors = [contributors]
        for author in contributors if isinstance(contributors, list) else []:
            if isinstance(author, dict) and author.get("name"):
                authors.append(str(author["name"]))
            elif isinstance(author, str):
                authors.append(author)
        cover: str | None = None
        links = item.get("links") if isinstance(item.get("links"), list) else []
        for link in links:
            if not isinstance(link, dict):
                continue
            rel = str(link.get("rel") or "")
            if "image" in rel and link.get("href"):
                cover = str(link["href"])
                break
        external_ids: dict[str, str] = {}
        identifiers = item.get("identifier") or item.get("identifiers")
        if isinstance(identifiers, str):
            external_ids["opds"] = identifiers
        elif isinstance(identifiers, dict):
            external_ids.update({str(key): str(value) for key, value in identifiers.items()})
        titles.append(
            RawTitle(
                source_id=OPDS_SOURCE_ID,
                native_id=native_id,
                title=name,
                authors=authors,
                cover_url=cover,
                description=str(item.get("description") or "") or None,
                original_language=item.get("language"),
                extra={"external_ids": external_ids} if external_ids else {},
            )
        )
    return titles


async def import_catalog(
    session: AsyncSession,
    document: dict[str, Any],
    *,
    settings: Settings,
    performed_by: str = "opds-import",
) -> int:
    """Import an OPDS 2.0 catalog into the canonical catalog (dedup applies)."""
    titles = raw_titles_from_opds(document)
    imported = 0
    for raw in titles:
        outcome = await upsert_title(
            session, raw, settings=settings, performed_by=performed_by
        )
        if outcome.created:
            imported += 1
    logger.info("OPDS catalog imported: %d new title(s) of %d", imported, len(titles))
    return imported
