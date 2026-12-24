"""Title deduplication: deterministic → fuzzy → manual (D-07).

Three stages, exactly as frozen in ``docs/DECISIONS.md``:

1. **deterministic** - a shared external identifier (MangaDex UUID, MAL/AniList id,
   ISBN) or the same ``(source_id, native_id)`` pair means "same title" and is merged
   immediately;
2. **fuzzy** - normalised title + authors + year (±1) + chapter-count proximity produce
   a score in ``[0, 1]``. ``score >= MANGAFLOW_DEDUP_AUTO_THRESHOLD`` (0.92) merges,
   ``MANGAFLOW_DEDUP_REVIEW_THRESHOLD`` (0.72) queues a ``dedup_candidates`` row for the
   user, anything lower is ignored;
3. **manual** - ``POST /titles/{id}/merge`` and ``POST /titles/{id}/unmerge``.

Every merge is journaled in ``title_merges``; ``unmerge`` replays that journal and is
therefore a real inverse operation (invariant 10 in ``docs/CONTRACTS.md`` section 8).

The module has no dependency on FastAPI: the update worker and the API share it.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import String, cast, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.metrics import record_dedup_candidate, record_dedup_merge
from app.core.timeutil import utcnow
from app.db.models_v2 import Chapter, DedupCandidate, KnownChapter, KnownTitle, Title, TitleMerge
from app.sources.models import RawTitle

logger = get_logger("dedup")

#: Katakana -> hiragana shift (0x30A1..0x30F6 -> 0x3041..0x3096).
_KANA_START, _KANA_END, _KANA_SHIFT = 0x30A1, 0x30F6, 0x60

_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")

#: Weights of the fuzzy score; they sum to 1.0.
WEIGHTS: dict[str, float] = {"title": 0.6, "authors": 0.2, "year": 0.1, "chapters": 0.1}

#: A field one side simply does not have cannot produce evidence: neutral value.
NEUTRAL_COMPONENT = 0.5


def fold_kana(value: str) -> str:
    """Fold katakana onto hiragana so ``カナ`` and ``かな`` compare equal."""
    return "".join(
        chr(ord(char) - _KANA_SHIFT) if _KANA_START <= ord(char) <= _KANA_END else char
        for char in value
    )


def normalize_title(value: str | None) -> str:
    """Normalise a title for fuzzy comparison.

    NFKC, katakana folding, romaji diacritic stripping (NFD + combining marks),
    case folding, punctuation removal and whitespace collapsing.
    """
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = fold_kana(text)
    text = unicodedata.normalize("NFD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.casefold()
    text = _PUNCT_RE.sub(" ", text)
    return _SPACE_RE.sub(" ", text).strip()


def tokens(value: str) -> set[str]:
    """Token set of an already normalised string."""
    return {item for item in value.split(" ") if item}


def title_similarity(left: str, right: str) -> float:
    """Similarity of two already normalised titles (0..1).

    The maximum of the character-level ratio and the token-level Jaccard index: the
    first copes with typos, the second with reordered subtitles.
    """
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    ratio = SequenceMatcher(None, left, right).ratio()
    left_tokens, right_tokens = tokens(left), tokens(right)
    if left_tokens and right_tokens:
        jaccard = len(left_tokens & right_tokens) / len(left_tokens | right_tokens)
        ratio = max(ratio, jaccard)
    return round(min(1.0, max(0.0, ratio)), 6)


def _best_title_similarity(left: TitleMeta, right: TitleMeta) -> float:
    """Best similarity over every known title variant of both sides."""
    left_variants = [normalize_title(left.title), *(normalize_title(item) for item in left.alt_titles)]
    right_variants = [
        normalize_title(right.title),
        *(normalize_title(item) for item in right.alt_titles),
    ]
    best = 0.0
    for first in left_variants:
        for second in right_variants:
            best = max(best, title_similarity(first, second))
    return best


def _component(value: float | None) -> float:
    """Missing evidence is neutral, not negative."""
    return NEUTRAL_COMPONENT if value is None else value


def name_similarity(first: str | None, second: str | None) -> float | None:
    """Similarity of two contributor names (``None`` when one side is unknown)."""
    if not first or not second:
        return None
    return title_similarity(normalize_title(first), normalize_title(second))


@dataclass(slots=True)
class TitleMeta:
    """Adapter-independent view of a title used by the matcher."""

    title_id: str
    source_id: str
    native_id: str
    title: str
    alt_titles: list[str] = field(default_factory=list)
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    chapters_count: int | None = None
    external_ids: dict[str, Any] = field(default_factory=dict)
    cover_url: str | None = None

    @property
    def normalized_title(self) -> str:
        """Normalised primary title."""
        return normalize_title(self.title)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly summary for ``evidence`` payloads."""
        return {
            "title_id": self.title_id,
            "source_id": self.source_id,
            "native_id": self.native_id,
            "title": self.title,
            "year": self.year,
            "chapters_count": self.chapters_count,
            "external_ids": dict(self.external_ids),
        }


def external_ids_from_raw(raw: RawTitle) -> dict[str, Any]:
    """Collect ``external_ids`` from an adapter payload.

    Adapters may expose the mapping directly (``RawTitle.external_ids``, v2 contract in
    ``docs/CONTRACTS.md`` section 3) or inside ``extra``; ``extra`` also routinely holds
    ``mal_id``/``anilist_id`` style keys which are picked up here.
    """
    collected: dict[str, Any] = {}
    direct = getattr(raw, "external_ids", None)
    if isinstance(direct, dict):
        collected.update({str(key): value for key, value in direct.items() if value})
    extra = raw.extra if isinstance(raw.extra, dict) else {}
    nested = extra.get("external_ids")
    if isinstance(nested, dict):
        collected.update({str(key): value for key, value in nested.items() if value})
    for key, value in extra.items():
        lowered = str(key).casefold()
        if lowered in {"mal", "mal_id", "anilist", "anilist_id", "isbn", "mangadex"} and value:
            collected.setdefault(lowered.replace("_id", ""), value)
    return {key: str(value) for key, value in collected.items() if value not in ("", None)}


def meta_from_raw(raw: RawTitle, *, title_id: str | None = None) -> TitleMeta:
    """Build a :class:`TitleMeta` from an adapter title."""
    return TitleMeta(
        title_id=title_id or f"{raw.source_id}:{raw.native_id}",
        source_id=raw.source_id,
        native_id=raw.native_id,
        title=raw.title or raw.native_id,
        alt_titles=list(raw.alt_titles or []),
        authors=list(raw.authors or []),
        year=raw.year,
        chapters_count=raw.chapters_count,
        external_ids=external_ids_from_raw(raw),
        cover_url=raw.cover_url,
    )


def meta_from_row(row: Title) -> TitleMeta:
    """Build a :class:`TitleMeta` from a ``titles`` row."""
    return TitleMeta(
        title_id=row.id,
        source_id=row.primary_source_id,
        native_id=row.native_id,
        title=row.title,
        alt_titles=list(row.alt_titles or []),
        authors=list(row.authors or []),
        year=row.year,
        chapters_count=row.chapters_count,
        external_ids=dict(row.external_ids or {}),
        cover_url=row.cover_url,
    )


def shared_external_ids(
    left: dict[str, Any], right: dict[str, Any]
) -> dict[str, str]:
    """External identifiers both sides agree on (value equality, key-insensitive)."""
    shared: dict[str, str] = {}
    for key, value in (left or {}).items():
        if value in (None, ""):
            continue
        counterpart = (right or {}).get(key)
        if counterpart is None:
            lowered = str(key).casefold()
            for other_key, other_value in (right or {}).items():
                if str(other_key).casefold() == lowered:
                    counterpart = other_value
                    break
        if counterpart is not None and str(counterpart) == str(value):
            shared[str(key)] = str(value)
    return shared


def deterministic_match(left: TitleMeta, right: TitleMeta) -> dict[str, str] | None:
    """Return the shared evidence when the pair is *certainly* the same title."""
    if left.source_id == right.source_id and left.native_id == right.native_id:
        return {"native_id": left.native_id, "source_id": left.source_id}
    shared = shared_external_ids(left.external_ids, right.external_ids)
    return shared or None


def score_pair(left: TitleMeta, right: TitleMeta) -> tuple[float, dict[str, Any]]:
    """Fuzzy score of two titles plus an explainable component breakdown.

    Components: title variants (0.6), authors (0.2), year ±1 (0.1), chapter-count
    proximity (0.1). Missing data scores neutral, and a contradiction (years two apart,
    or clearly different authors) applies a veto factor so a wrong merge cannot reach
    the auto threshold.
    """
    title_score = _best_title_similarity(left, right)
    author_score: float | None = None
    if left.authors and right.authors:
        author_score = max(
            (
                _component(name_similarity(first, second))
                for first in left.authors
                for second in right.authors
            ),
            default=NEUTRAL_COMPONENT,
        )
    if left.year is not None and right.year is not None:
        year_score: float | None = 1.0 if abs(left.year - right.year) <= 1 else 0.0
    else:
        year_score = None
    if left.chapters_count and right.chapters_count:
        largest = max(left.chapters_count, right.chapters_count)
        delta = abs(left.chapters_count - right.chapters_count)
        chapters_score: float | None = round(max(0.0, 1.0 - delta / largest), 6)
    else:
        chapters_score = None

    score = (
        WEIGHTS["title"] * title_score
        + WEIGHTS["authors"] * _component(author_score)
        + WEIGHTS["year"] * _component(year_score)
        + WEIGHTS["chapters"] * _component(chapters_score)
    )

    veto: str | None = None
    if year_score == 0.0:
        score *= 0.5
        veto = "year_gap"
    if author_score is not None and author_score < 0.4:
        score *= 0.5
        veto = "author_conflict" if veto is None else f"{veto}+author_conflict"

    evidence: dict[str, Any] = {
        "components": {
            "title": round(title_score, 6),
            "authors": None if author_score is None else round(author_score, 6),
            "year": year_score,
            "chapters": chapters_score,
        },
        "weights": dict(WEIGHTS),
        "normalized_title": left.normalized_title,
        "candidate_normalized_title": right.normalized_title,
        "shared_external_ids": shared_external_ids(left.external_ids, right.external_ids),
    }
    if veto:
        evidence["veto"] = veto
    return round(min(1.0, max(0.0, score)), 6), evidence


# --------------------------------------------------------------------------- #
# Merging / unmerging.
# --------------------------------------------------------------------------- #
def _merge_id() -> str:
    """Fresh merge journal id."""
    return f"mrg_{uuid.uuid4().hex[:16]}"


def _candidate_id() -> str:
    """Fresh dedup candidate id."""
    return f"ddc_{uuid.uuid4().hex[:16]}"


def _ordered_pair(left: str, right: str) -> tuple[str, str]:
    """Stable ordering of a candidate pair (the table has a unique constraint)."""
    return (left, right) if left <= right else (right, left)


async def _union_json(session: AsyncSession, canonical: Title, merged: Title) -> None:
    """Merge the list/mapping columns of ``merged`` into ``canonical``."""
    canonical.external_ids = {**(merged.external_ids or {}), **(canonical.external_ids or {})}
    canonical.alt_titles = list(
        dict.fromkeys([*(canonical.alt_titles or []), *(merged.alt_titles or []), merged.title])
    )
    canonical.genres = list(dict.fromkeys([*(canonical.genres or []), *(merged.genres or [])]))
    canonical.tags = list(dict.fromkeys([*(canonical.tags or []), *(merged.tags or [])]))
    canonical.authors = list(dict.fromkeys([*(canonical.authors or []), *(merged.authors or [])]))
    canonical.artists = list(dict.fromkeys([*(canonical.artists or []), *(merged.artists or [])]))
    if canonical.chapters_count is None and merged.chapters_count is not None:
        canonical.chapters_count = merged.chapters_count
    if not canonical.cover_url and merged.cover_url:
        canonical.cover_url = merged.cover_url
    if not canonical.description and merged.description:
        canonical.description = merged.description
    canonical.is_merged = True
    canonical.updated_at = utcnow()


async def merge_titles(
    session: AsyncSession,
    canonical: Title,
    merged: Title,
    *,
    method: str,
    score: float | None = None,
    performed_by: str | None = None,
    evidence: dict[str, Any] | None = None,
) -> TitleMerge:
    """Merge ``merged`` into ``canonical`` and journal the operation.

    The absorbed row is kept (``is_merged = True``) so :func:`unmerge_titles` can put
    everything back: chapters remember their original title in
    ``chapters.merged_from_title_id``.

    The call is **idempotent**: both rows are first reduced to their merge-group root,
    and a merge inside one group is a no-op that returns the existing journal. That is
    what makes a repeated crawl safe - it can never create a second, mutually inverse
    journal, so ``unmerge`` keeps working after any number of passes.
    """
    if canonical.id == merged.id:
        raise ValueError("a title cannot be merged into itself")

    canonical = await canonical_of(session, canonical)
    merged = await canonical_of(session, merged)
    if canonical.id == merged.id:
        existing = await _active_journal_for(session, canonical.id)
        if existing is None:  # pragma: no cover - defensive: same root, no journal
            raise ValueError("a title cannot be merged into itself")
        logger.debug(
            "merge of %s into %s is a no-op (already one group)",
            merged.id,
            canonical.id,
        )
        return existing

    journal = TitleMerge(
        id=_merge_id(),
        canonical_title_id=canonical.id,
        merged_title_ids=[merged.id],
        score=score,
        method=method,
        performed_by=performed_by or "system",
        created_at=utcnow(),
    )
    session.add(journal)
    await _union_json(session, canonical, merged)
    # ``is_merged`` means "this row takes part in a merge": true for the canonical
    # target and for every absorbed row, and cleared again by ``unmerge_titles``.
    merged.is_merged = True

    await session.execute(
        update(Chapter)
        .where(Chapter.title_id == merged.id)
        .values(title_id=canonical.id, merged_from_title_id=merged.id)
    )
    await session.execute(
        update(KnownChapter)
        .where(KnownChapter.title_id == merged.id)
        .values(title_id=canonical.id, merged_from_title_id=merged.id)
    )
    await session.execute(
        update(KnownTitle).where(KnownTitle.title_id == merged.id).values(title_id=canonical.id)
    )
    await session.flush()
    record_dedup_merge(method=method, score=score if score is not None else 1.0)
    logger.info(
        "merged title %s into %s (method=%s, score=%s)",
        merged.id,
        canonical.id,
        method,
        score,
    )
    if evidence:
        logger.debug("merge evidence for %s: %s", journal.id, evidence)
    return journal


async def unmerge_titles(
    session: AsyncSession,
    title_id: str,
    *,
    merge_id: str | None = None,
    performed_by: str | None = None,
) -> TitleMerge | None:
    """Undo a merge and return its journal row (``None`` when nothing to undo).

    ``title_id`` may be the canonical title or one of the absorbed ones.
    """
    query = select(TitleMerge).where(TitleMerge.reverted_at.is_(None))
    if merge_id:
        query = query.where(TitleMerge.id == merge_id)
    else:
        query = query.where(
            or_(
                TitleMerge.canonical_title_id == title_id,
                cast(TitleMerge.merged_title_ids, String).like(f'%"{title_id}"%'),
            )
        )
    journal = await session.scalar(query.order_by(TitleMerge.created_at.desc()).limit(1))
    if journal is None:
        return None

    canonical = await session.get(Title, journal.canonical_title_id)
    for merged_id in list(journal.merged_title_ids or []):
        merged = await session.get(Title, merged_id)
        if merged is not None:
            merged.is_merged = False
            merged.updated_at = utcnow()
        await session.execute(
            update(Chapter)
            .where(Chapter.merged_from_title_id == merged_id)
            .values(title_id=merged_id, merged_from_title_id=None)
        )
        await session.execute(
            update(KnownChapter)
            .where(KnownChapter.merged_from_title_id == merged_id)
            .values(title_id=merged_id, merged_from_title_id=None)
        )
    # known_titles points back at the row that really owns (source_id, native_id).
    if canonical is not None:
        rows = list(
            (
                await session.scalars(
                    select(KnownTitle).where(KnownTitle.title_id == canonical.id)
                )
            ).all()
        )
        for row in rows:
            owner = await session.scalar(
                select(Title).where(
                    Title.primary_source_id == row.source_id,
                    Title.native_id == row.native_id,
                )
            )
            if owner is not None and not owner.is_merged:
                row.title_id = owner.id
    journal.reverted_at = utcnow()
    if performed_by:
        journal.performed_by = performed_by
    await session.flush()
    if canonical is not None:
        still_active = await session.scalar(
            select(TitleMerge.id).where(
                TitleMerge.canonical_title_id == canonical.id,
                TitleMerge.reverted_at.is_(None),
            )
        )
        canonical.is_merged = still_active is not None
        await session.flush()
    logger.info("unmerged journal %s (canonical=%s)", journal.id, journal.canonical_title_id)
    return journal


# --------------------------------------------------------------------------- #
# Candidate search + ingestion.
# --------------------------------------------------------------------------- #
async def find_deterministic(
    session: AsyncSession, meta: TitleMeta, *, exclude_id: str | None = None
) -> Title | None:
    """Find a ``titles`` row that shares a native id or an external id with ``meta``.

    ``exclude_id`` skips the row that was just ingested for this very title: it matches
    its own external ids, and returning it would hide a real match from another source.
    """
    exact = await session.scalar(
        select(Title).where(
            Title.primary_source_id == meta.source_id, Title.native_id == meta.native_id
        )
    )
    if exact is not None:
        canonical = await canonical_of(session, exact)
        if canonical.id != exclude_id:
            return canonical
    if not meta.external_ids:
        return None
    values = [str(value) for value in meta.external_ids.values() if value]
    if not values:
        return None
    # Portable pre-filter on the JSON text, then an exact comparison in Python.
    conditions = [cast(Title.external_ids, String).like(f'%"{value}"%') for value in values]
    rows = list((await session.scalars(select(Title).where(or_(*conditions)).limit(200))).all())
    for row in rows:
        row = await canonical_of(session, row)
        if exclude_id is not None and row.id == exclude_id:
            continue
        if shared_external_ids(meta.external_ids, dict(row.external_ids or {})):
            return row
    return None


async def canonical_of(session: AsyncSession, row: Title) -> Title:
    """Resolve a title to its merge target (``row`` itself when standalone).

    Ingesting a title we already absorbed must not create a second merge journal: the
    match is redirected to the canonical row, which makes re-crawling idempotent.
    The walk is transitive, so joining two existing groups (A absorbs B, later A is
    absorbed into C) keeps resolving to the single root C for every member.
    """
    current = row
    seen: set[str] = {row.id}
    for _ in range(32):  # bounded: the journal graph is a shallow tree
        if not current.is_merged:
            return current
        parent_id = await _parent_of(session, current.id)
        if parent_id is None or parent_id in seen:
            return current
        parent = await session.get(Title, parent_id)
        if parent is None:
            return current
        seen.add(parent_id)
        current = parent
    return current


async def _parent_of(session: AsyncSession, title_id: str) -> str | None:
    """Canonical id that absorbed ``title_id`` in an active journal (``None`` if none)."""
    journals = list(
        (
            await session.scalars(
                select(TitleMerge)
                .where(TitleMerge.reverted_at.is_(None))
                .order_by(TitleMerge.created_at.asc())
                .limit(500)
            )
        ).all()
    )
    for journal in journals:
        if title_id in [str(item) for item in (journal.merged_title_ids or [])]:
            return journal.canonical_title_id
    return None


async def _active_journal_for(session: AsyncSession, canonical_id: str) -> TitleMerge | None:
    """Newest active journal rooted at ``canonical_id``."""
    return await session.scalar(
        select(TitleMerge)
        .where(
            TitleMerge.canonical_title_id == canonical_id,
            TitleMerge.reverted_at.is_(None),
        )
        .order_by(TitleMerge.created_at.desc())
        .limit(1)
    )


async def merge_group(session: AsyncSession, row: Title) -> tuple[Title, int]:
    """``(group root, number of active journals in the group)`` for ``row``."""
    root = await canonical_of(session, row)
    count = int(
        await session.scalar(
            select(func.count())
            .select_from(TitleMerge)
            .where(
                TitleMerge.canonical_title_id == root.id,
                TitleMerge.reverted_at.is_(None),
            )
        )
        or 0
    )
    return root, count


def order_groups(
    left: tuple[Title, int], right: tuple[Title, int]
) -> tuple[Title, Title]:
    """Deterministic ``(canonical, absorbed)`` choice for two merge groups.

    The group that already exists (more journals) wins, so an automatic pass never
    steals the canonical role from a group the user or an earlier pass created; two
    standalone titles are ordered by id, which keeps the result stable across crawls.
    """
    (left_root, left_count), (right_root, right_count) = left, right
    if left_count != right_count:
        return (
            (left_root, right_root)
            if left_count > right_count
            else (right_root, left_root)
        )
    return (
        (left_root, right_root)
        if left_root.id <= right_root.id
        else (right_root, left_root)
    )


async def fuzzy_candidates(
    session: AsyncSession, meta: TitleMeta, *, limit: int = 50
) -> list[Title]:
    """Bounded candidate set for the fuzzy stage.

    ``known_titles`` is the cheap index (it stores ``normalized_title``); a prefix match
    on ``lower(title)`` widens the net for titles that were never crawled by us.
    """
    normalized = meta.normalized_title
    if not normalized:
        return []
    ids: list[str] = []
    rows = list(
        (
            await session.scalars(
                select(KnownTitle)
                .where(KnownTitle.normalized_title == normalized)
                .limit(limit)
            )
        ).all()
    )
    ids.extend(row.title_id for row in rows if row.title_id)
    prefix = normalized[:8].strip()
    if prefix:
        by_title = list(
            (
                await session.scalars(
                    select(Title.id)
                    .where(func.lower(Title.title).like(f"%{prefix}%"))
                    .limit(limit)
                )
            ).all()
        )
        ids.extend(item for item in by_title if item)
    unique = list(dict.fromkeys(item for item in ids if item and item != meta.title_id))
    if not unique:
        return []
    found = list((await session.scalars(select(Title).where(Title.id.in_(unique)))).all())
    return found[:limit]


@dataclass(slots=True)
class DedupOutcome:
    """What happened to one ingested title."""

    title: Title
    created: bool
    merged: bool = False
    merge_id: str | None = None
    candidate_id: str | None = None
    candidate_status: str | None = None
    method: str = "new"
    score: float | None = None
    evidence: dict[str, Any] = field(default_factory=dict)


async def queue_candidate(
    session: AsyncSession,
    left_title_id: str,
    right_title_id: str,
    *,
    score: float,
    method: str,
    evidence: dict[str, Any],
) -> DedupCandidate | None:
    """Insert (or refresh) a fuzzy candidate; returns ``None`` for a known pair."""
    first, second = _ordered_pair(left_title_id, right_title_id)
    existing = await session.scalar(
        select(DedupCandidate).where(
            DedupCandidate.left_title_id == first,
            DedupCandidate.right_title_id == second,
        )
    )
    if existing is not None:
        if existing.status == "pending":
            existing.score = max(existing.score, score)
            existing.evidence = evidence
        return None
    candidate = DedupCandidate(
        id=_candidate_id(),
        left_title_id=first,
        right_title_id=second,
        score=score,
        method=method,
        evidence=evidence,
        status="pending",
        created_at=utcnow(),
    )
    session.add(candidate)
    await session.flush()
    record_dedup_candidate(status="pending", score=score)
    return candidate


async def upsert_title(
    session: AsyncSession,
    raw: RawTitle,
    *,
    settings: Settings,
    canonical_title_id: str | None = None,
    performed_by: str = "update-worker",
) -> DedupOutcome:
    """Create or refresh the canonical row for ``raw`` and run the dedup stages.

    ``known_titles`` is *the* novelty marker (section 6): ``first_seen_at`` is never
    rewritten, so running the crawl twice cannot create duplicates.
    """
    from app.core.ids import encode_global_id  # local import: avoids an import cycle

    meta = meta_from_raw(raw)
    global_id = canonical_title_id or encode_global_id(raw.source_id, raw.native_id)
    now = utcnow()

    known = await session.get(KnownTitle, (raw.source_id, raw.native_id))
    created = known is None
    if known is None:
        known = KnownTitle(
            source_id=raw.source_id,
            native_id=raw.native_id,
            external_ids=meta.external_ids,
            normalized_title=meta.normalized_title,
            title_id=global_id,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(known)
    else:
        known.external_ids = {**(known.external_ids or {}), **meta.external_ids}
        known.normalized_title = meta.normalized_title or known.normalized_title
        known.last_seen_at = now

    row = await session.get(Title, global_id)
    if row is None:
        row = Title(
            id=global_id,
            primary_source_id=raw.source_id,
            native_id=raw.native_id,
            external_ids=meta.external_ids,
            title=raw.title or raw.native_id,
            alt_titles=list(raw.alt_titles or []),
            cover_url=raw.cover_url,
            description=raw.description,
            content_type=raw.type,
            status=raw.status,
            year=raw.year,
            original_language=raw.original_language,
            rating=raw.rating,
            genres=list(raw.genres or []),
            tags=list(raw.tags or []),
            authors=list(raw.authors or []),
            artists=list(raw.artists or []),
            chapters_count=raw.chapters_count,
            source_url=raw.source_url,
            is_merged=False,
            fetched_at=now,
            updated_at=now,
        )
        session.add(row)
    else:
        row.external_ids = {**(row.external_ids or {}), **meta.external_ids}
        row.alt_titles = list(dict.fromkeys([*(row.alt_titles or []), *(raw.alt_titles or [])]))
        row.cover_url = row.cover_url or raw.cover_url
        row.rating = raw.rating if raw.rating is not None else row.rating
        row.chapters_count = raw.chapters_count or row.chapters_count
        row.status = raw.status or row.status
        row.updated_at = now
    await session.flush()
    known.title_id = row.id
    outcome = DedupOutcome(title=row, created=created, method="new")

    if not settings.dedup_enabled:
        return outcome

    # Both stages work on merge-group roots: a row that a previous pass absorbed is
    # represented by its canonical title, which is what keeps re-crawling idempotent.
    row_group = await merge_group(session, row)

    match = await find_deterministic(session, meta, exclude_id=row.id)
    if match is not None:
        other_group = await merge_group(session, match)
        if row_group[0].id != other_group[0].id:
            canonical, absorbed = order_groups(row_group, other_group)
            journal = await merge_titles(
                session,
                canonical,
                absorbed,
                method="external_id",
                score=1.0,
                performed_by=performed_by,
            )
            outcome.merge_id = journal.id
            outcome.method = "external_id"
            outcome.score = 1.0
        else:
            # Same group already: nothing to journal, but the outcome still reports the
            # title as merged so callers do not count it as a new title.
            outcome.method = "already_merged"
            outcome.score = 1.0
        known.title_id = row_group[0].id
        outcome.title = row_group[0]
        outcome.merged = True
        return outcome

    best: tuple[float, tuple[Title, int], dict[str, Any]] | None = None
    for candidate in await fuzzy_candidates(session, meta):
        if candidate.id == row.id:
            continue
        candidate_group = await merge_group(session, candidate)
        if candidate_group[0].id == row_group[0].id:
            continue  # already the same title: merging would only add noise
        score, evidence = score_pair(meta, meta_from_row(candidate_group[0]))
        if best is None or score > best[0]:
            best = (score, candidate_group, evidence)

    if best is None:
        return outcome

    score, other_group, evidence = best
    if score >= settings.dedup_auto_threshold:
        canonical, absorbed = order_groups(row_group, other_group)
        journal = await merge_titles(
            session,
            canonical,
            absorbed,
            method="fuzzy",
            score=score,
            performed_by=performed_by,
            evidence=evidence,
        )
        known.title_id = canonical.id
        outcome.title = canonical
        outcome.merged = True
        outcome.merge_id = journal.id
        outcome.method = "fuzzy"
        outcome.score = score
        outcome.evidence = evidence
    elif score >= settings.dedup_review_threshold:
        candidate = await queue_candidate(
            session,
            other_group[0].id,
            row_group[0].id,
            score=score,
            method="fuzzy",
            evidence=evidence,
        )
        if candidate is not None:
            outcome.candidate_id = candidate.id
            outcome.candidate_status = candidate.status
        outcome.method = "fuzzy_review"
        outcome.score = score
        outcome.evidence = evidence
    else:
        outcome.method = "below_threshold"
        outcome.score = score
    return outcome


async def resolve_candidate(
    session: AsyncSession,
    candidate: DedupCandidate,
    *,
    action: str,
    performed_by: str = "user",
) -> DedupCandidate:
    """Apply an ``accept``/``reject`` decision to a queued candidate."""
    if action not in {"accept", "reject"}:
        raise ValueError(f"unsupported candidate action: {action!r}")
    if action == "accept":
        left = await session.get(Title, candidate.left_title_id)
        right = await session.get(Title, candidate.right_title_id)
        if left is None or right is None:
            from app.core.errors import NotFoundError

            raise NotFoundError("One of the candidate titles no longer exists")
        await merge_titles(
            session,
            left,
            right,
            method="manual",
            score=candidate.score,
            performed_by=performed_by,
            evidence=dict(candidate.evidence or {}),
        )
        candidate.status = "accepted"
        record_dedup_candidate(status="accepted", score=candidate.score)
    else:
        candidate.status = "rejected"
        record_dedup_candidate(status="rejected", score=candidate.score)
    candidate.resolved_at = utcnow()
    await session.flush()
    return candidate
