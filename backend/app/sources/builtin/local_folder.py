"""Local folder adapter: your own manga files, on your own disk.

The adapter never downloads anything. It indexes a directory the operator
configured and serves the images through a **signed** local-file endpoint, so the
``/image`` proxy can keep rejecting everything that is not http(s).

Recognized layout (all optional, detected automatically):

* ``<root>/<Title>/<Chapter>/*.jpg`` - chapter sub-folders;
* ``<root>/<Title>/*.jpg``          - loose images = one chapter;
* ``<root>/<Title>.cbz`` / ``.zip``  - one chapter per archive;
* ``<root>/*.jpg``                  - the root itself becomes a single title.

Config: ``{"path": "D:/manga", "title": "...", "language": "ru",
"type": "manga", "extensions": [".jpg", ".png"]}``.
"""

from __future__ import annotations

import os
import re
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.errors import NotFoundError, SourceConfigRequiredError, UpstreamError
from app.core.logging import get_logger
from app.core.tokens import create_file_token
from app.services.images import local_file_url
from app.services.metadata import (
    coerce_year,
    normalize_genre_slug,
    normalize_language,
    normalize_type,
    parse_chapter_number,
    unique_preserving_order,
)
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import (
    ChapterList,
    RawChapter,
    RawPage,
    RawTitle,
    SearchQuery,
    SearchResult,
)

logger = get_logger("sources.local")

#: Native id used for "the configured root itself is the title".
ROOT_ID = "."
DEFAULT_EXTENSIONS: tuple[str, ...] = (
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".avif",
    ".gif",
    ".bmp",
)
ARCHIVE_EXTENSIONS: tuple[str, ...] = (".cbz", ".zip")


def natural_key(value: str) -> tuple[Any, ...]:
    """Case-insensitive natural sort key (``ch2`` sorts before ``ch10``)."""
    return tuple(
        int(part) if part.isdigit() else part
        for part in re.split(r"(\d+)", str(value).casefold())
    )


@dataclass(slots=True)
class _LocalEntry:
    """One title or chapter found on disk."""

    native_id: str
    path: Path
    is_archive: bool
    name: str


class LocalFolderAdapter(SourceAdapter):
    """Sources the user's own files; needs ``{"path": "..."}``."""

    id = "localfolder"
    name = "Local folder"
    version = "1.0.0"
    icon_url = None
    homepage = None
    languages = ()
    content_types = ("manga", "manhwa", "manhua")
    capabilities = SourceCapabilities(
        search=True,
        browse=True,
        chapters=True,
        pages=True,
        genres=False,
        requires_network=False,
    )
    requires_config = True
    legal_note = (
        "Reads only files from a folder you configured on this machine. MangaFlow "
        "ships no content; you are responsible for the files you point it at."
    )
    config_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute path to the folder with your own manga files.",
            },
            "title": {"type": "string", "description": "Override the root title name."},
            "language": {"type": "string", "description": "Language code of the files."},
            "type": {
                "type": "string",
                "enum": ["manga", "manhwa", "manhua"],
                "description": "Force a content type for every title.",
            },
            "extensions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Image extensions to index (defaults to common ones).",
            },
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    # ----------------------------------------------------------------- config
    @property
    def _extensions(self) -> tuple[str, ...]:
        configured = self.config.get("extensions")
        if isinstance(configured, list) and configured:
            normalized = tuple(
                str(item).lower() if str(item).startswith(".") else f".{str(item).lower()}"
                for item in configured
                if str(item).strip()
            )
            if normalized:
                return normalized
        return DEFAULT_EXTENSIONS

    def _root(self) -> Path | None:
        raw = self.config.get("path")
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            return Path(raw).expanduser().resolve()
        except OSError:  # pragma: no cover - invalid path on this OS
            return None

    def is_configured(self) -> bool:
        root = self._root()
        return root is not None and root.is_dir()

    def config_status(self) -> tuple[bool, str | None]:
        if self._root() is None:
            return (
                False,
                f"Source '{self.id}' requires configuration: POST "
                f"/sources/{self.id}/config with {{\"path\": \"...\"}}",
            )
        if not self.is_configured():
            return False, f"Source '{self.id}' path does not exist on this host"
        return True, None

    def _require_root(self) -> Path:
        root = self._root()
        if root is None or not root.is_dir():
            raise SourceConfigRequiredError(
                f"Source '{self.id}' is not configured with a readable folder"
            )
        return root

    # ------------------------------------------------------------ filesystem
    def _is_image(self, path: Path) -> bool:
        return path.suffix.lower() in self._extensions

    def _resolve(self, native_id: str) -> Path:
        """Resolve a native id inside the configured root (no path traversal)."""
        root = self._require_root()
        if not native_id or native_id == ROOT_ID:
            return root
        candidate = (root / native_id).resolve()
        if candidate != root and root not in candidate.parents:
            raise NotFoundError("Path escapes the configured folder")
        return candidate

    @staticmethod
    def _relative(path: Path, root: Path) -> str:
        relative = path.relative_to(root).as_posix()
        return relative or ROOT_ID

    def _image_files(self, directory: Path) -> list[Path]:
        try:
            files = [
                entry
                for entry in directory.iterdir()
                if entry.is_file() and self._is_image(entry)
            ]
        except OSError as exc:  # pragma: no cover - permissions
            logger.warning("cannot list %s: %s", directory, exc)
            return []
        return sorted(files, key=lambda item: natural_key(item.name))

    def _archive_entries(self, archive: Path) -> list[str]:
        try:
            with zipfile.ZipFile(archive) as zip_file:
                names = [
                    name
                    for name in zip_file.namelist()
                    if not name.endswith("/") and self._is_image(Path(name))
                ]
        except (zipfile.BadZipFile, OSError) as exc:
            logger.warning("cannot read archive %s: %s", archive.name, exc)
            return []
        return sorted(names, key=natural_key)

    def _title_entries(self) -> list[_LocalEntry]:
        """Direct children that look like titles (or the root itself)."""
        root = self._require_root()
        entries: list[_LocalEntry] = []
        try:
            children = list(root.iterdir())
        except OSError as exc:  # pragma: no cover - permissions
            logger.warning("cannot list %s: %s", root, exc)
            return []
        for child in sorted(children, key=lambda item: natural_key(item.name)):
            if child.name.startswith("."):
                continue
            if child.is_dir():
                entries.append(
                    _LocalEntry(self._relative(child, root), child, False, child.name)
                )
            elif child.suffix.lower() in ARCHIVE_EXTENSIONS:
                entries.append(
                    _LocalEntry(self._relative(child, root), child, True, child.stem)
                )
        if entries:
            return entries
        if self._image_files(root):
            name = str(self.config.get("title") or root.name)
            return [_LocalEntry(ROOT_ID, root, False, name)]
        return []

    def _find_title(self, native_id: str) -> _LocalEntry:
        for entry in self._title_entries():
            if entry.native_id == native_id:
                return entry
        raise NotFoundError(f"Local title '{native_id}' was not found")

    def _chapter_entries(self, title_native_id: str) -> list[_LocalEntry]:
        title = self._resolve(title_native_id)
        if title.is_file():
            relative = self._relative(title, self._require_root())
            return [_LocalEntry(relative, title, True, title.stem)]
        entries: list[_LocalEntry] = []
        root = self._require_root()
        for child in sorted(title.iterdir(), key=lambda item: natural_key(item.name)):
            if child.name.startswith("."):
                continue
            if child.is_dir():
                entries.append(
                    _LocalEntry(self._relative(child, root), child, False, child.name)
                )
            elif child.suffix.lower() in ARCHIVE_EXTENSIONS:
                entries.append(
                    _LocalEntry(self._relative(child, root), child, True, child.stem)
                )
        if entries:
            return entries
        if self._image_files(title):
            return [_LocalEntry(self._relative(title, root), title, False, title.name)]
        return []

    def _find_chapter(self, chapter_native_id: str) -> _LocalEntry:
        path = self._resolve(chapter_native_id)
        if path.is_dir() or path.is_file():
            for title_id in {chapter_native_id, self._title_id_for(chapter_native_id)}:
                try:
                    for entry in self._chapter_entries(title_id):
                        if entry.native_id == chapter_native_id:
                            return entry
                except (NotFoundError, SourceConfigRequiredError, OSError):
                    continue
        raise NotFoundError(f"Local chapter '{chapter_native_id}' was not found")

    def _title_id_for(self, chapter_native_id: str) -> str:
        """Which title owns this chapter (nearest indexed title root)."""
        target = self._resolve(chapter_native_id)
        best: str | None = None
        for entry in self._title_entries():
            candidate = self._resolve(entry.native_id)
            if candidate == target:
                return entry.native_id
            if (
                candidate.is_dir()
                and target != candidate
                and candidate in target.parents
                and (best is None or len(str(candidate)) > len(str(self._resolve(best))))
            ):
                best = entry.native_id
        return best if best is not None else chapter_native_id

    def _page_locators(self, chapter_native_id: str) -> list[tuple[str, str]]:
        """``(locator, filename)`` pairs for every page image of a chapter."""
        path = self._resolve(chapter_native_id)
        if path.is_file() and path.suffix.lower() in ARCHIVE_EXTENSIONS:
            return [
                (f"{path}!/{name}", Path(name).name)
                for name in self._archive_entries(path)
            ]
        if path.is_dir():
            return [(str(image), image.name) for image in self._image_files(path)]
        if path.is_file() and self._is_image(path):
            return [(str(path), path.name)]
        return []

    def _signed_url(self, locator: str) -> str:
        token = create_file_token(locator, self.settings.secret_key)
        return local_file_url(token)

    # ----------------------------------------------------------- conversions
    @staticmethod
    def _mtime_iso(path: Path) -> str | None:
        try:
            return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()
        except OSError:  # pragma: no cover
            return None

    def _raw_chapter(self, entry: _LocalEntry, title_native_id: str) -> RawChapter:
        locators = self._page_locators(entry.native_id)
        configured_language = normalize_language(self.config.get("language"))
        return RawChapter(
            source_id=self.id,
            native_id=entry.native_id,
            title_native_id=title_native_id,
            number=parse_chapter_number(entry.name),
            volume=None,
            title=entry.name,
            language=configured_language,
            pages_count=len(locators) or None,
            published_at=self._mtime_iso(entry.path),
            uploader=None,
            extra={"archive": entry.is_archive},
        )

    def _raw_title(self, entry: _LocalEntry) -> RawTitle:
        chapters = self._chapter_entries(entry.native_id)
        cover_locator: str | None = None
        if chapters:
            pages = self._page_locators(chapters[0].native_id)
            if pages:
                cover_locator = pages[0][0]
        configured_type = self.config.get("type")
        return RawTitle(
            source_id=self.id,
            native_id=entry.native_id,
            title=entry.name,
            alt_titles=[],
            cover_url=self._signed_url(cover_locator) if cover_locator else None,
            type=normalize_type(configured_type, None) if configured_type else None,
            status="unknown",
            year=coerce_year(self.config.get("year")),
            original_language=normalize_language(self.config.get("language")),
            genres=unique_preserving_order(
                normalize_genre_slug(item)
                for item in (self.config.get("genres") or [])
                if isinstance(item, str)
            ),
            tags=[],
            chapters_count=len(chapters),
            description=None,
            authors=[],
            artists=[],
            source_url=None,
            updated_at=self._mtime_iso(entry.path),
            extra={"local_path": str(entry.path)},
        )

    # --------------------------------------------------------------- contract
    async def health(self) -> None:
        """The source is healthy when the configured folder can be listed."""
        ready, message = self.config_status()
        if not ready:
            raise UpstreamError(message or "local folder is not configured")
        try:
            next(iter(self._require_root().iterdir()), None)
        except OSError as exc:
            raise UpstreamError(f"cannot read the configured folder: {exc}") from exc

    async def search(self, query: SearchQuery) -> SearchResult:
        """Filter the indexed local titles by name (other filters are best-effort)."""
        self._require_root()
        titles = [self._raw_title(entry) for entry in self._title_entries()]
        if query.q:
            needle = query.q.casefold()
            titles = [item for item in titles if needle in item.title.casefold()]
        if query.type:
            titles = [
                item
                for item in titles
                if normalize_type(item.type, item.original_language) == query.type
            ]
        if query.original_language:
            titles = [
                item
                for item in titles
                if item.original_language == query.original_language
            ]
        if query.sort == "title":
            titles.sort(key=lambda item: item.title.casefold())
        else:
            titles.sort(key=lambda item: natural_key(item.title))
        total = len(titles)
        start = max(0, (max(1, query.page) - 1) * query.page_size)
        page_items = titles[start : start + query.page_size]
        return SearchResult(
            items=page_items,
            total=total,
            page=max(1, query.page),
            page_size=query.page_size,
            has_more=start + len(page_items) < total,
        )

    async def get_title(self, native_id: str) -> RawTitle:
        """Fetch one indexed title."""
        return self._raw_title(self._find_title(native_id))

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        """List the chapters of one local title."""
        entries = self._chapter_entries(title_native_id)
        total = len(entries)
        start = max(0, (max(1, page) - 1) * page_size)
        window = entries[start : start + page_size]
        return ChapterList(
            items=[self._raw_chapter(entry, title_native_id) for entry in window],
            total=total,
            page=max(1, page),
            page_size=page_size,
            has_more=start + len(window) < total,
        )

    async def get_chapter(self, chapter_native_id: str) -> RawChapter:
        """Fetch one local chapter's metadata."""
        entry = self._find_chapter(chapter_native_id)
        return self._raw_chapter(entry, self._title_id_for(chapter_native_id))

    async def get_pages(self, chapter_native_id: str) -> list[RawPage]:
        """List page images as signed, relative URLs."""
        locators = self._page_locators(chapter_native_id)
        if not locators:
            raise NotFoundError(f"Chapter '{chapter_native_id}' has no readable images")
        return [
            RawPage(index=index, url=self._signed_url(locator))
            for index, (locator, _name) in enumerate(locators)
        ]

    def resolve_locator(self, locator: str) -> Path:
        """Validate a signed locator against the configured root (no traversal)."""
        raw_path, _, _entry = locator.partition("!/")
        candidate = Path(raw_path).resolve()
        root = self._require_root()
        if candidate != root and root not in candidate.parents:
            raise NotFoundError("Path escapes the configured folder")
        if not candidate.is_file():
            raise NotFoundError("Local file no longer exists")
        return candidate

    def read_locator(self, locator: str) -> bytes:
        """Read a page image from disk or from inside a CBZ/ZIP archive."""
        path, marker, entry = locator.partition("!/")
        resolved = self.resolve_locator(path if marker else locator)
        if not marker:
            try:
                return resolved.read_bytes()
            except OSError as exc:
                raise NotFoundError("Local file could not be read") from exc
        try:
            with zipfile.ZipFile(resolved) as zip_file:
                return zip_file.read(entry)
        except (KeyError, zipfile.BadZipFile, OSError) as exc:
            raise NotFoundError("Archive entry could not be read") from exc

    @staticmethod
    def is_locator_for_archive(locator: str) -> bool:
        """True when the locator points inside a CBZ/ZIP archive."""
        return "!/" in locator

    def allowed_roots(self) -> tuple[Path, ...]:
        """Roots this adapter serves from (used by the local-file endpoint)."""
        root = self._root()
        return (root,) if root is not None else ()

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<LocalFolderAdapter root={os.path.basename(str(self._root()))!r}>"


SOURCES = [LocalFolderAdapter]
