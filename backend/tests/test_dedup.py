"""Deduplication tests (D-07, invariants 9 and 10).

Deterministic merging, the fuzzy thresholds, the review queue and - most importantly -
the reversibility of a merge are all exercised against the real database.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.core.timeutil import utcnow
from app.db.models_v2 import Chapter, DedupCandidate, KnownChapter, Title, TitleMerge
from app.services.dedup import (
    deterministic_match,
    meta_from_raw,
    name_similarity,
    normalize_title,
    score_pair,
    unmerge_titles,
    upsert_title,
)
from app.services.title_view import merged_family, resolve_canonical, title_sources
from app.services.updates import run_update_pass
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import ChapterList, RawChapter, RawTitle, SearchResult
from sqlalchemy import func, select


def _raw(
    source_id: str,
    native_id: str,
    title: str,
    *,
    external_ids: dict[str, str] | None = None,
    authors: list[str] | None = None,
    year: int | None = None,
    chapters_count: int | None = None,
    alt_titles: list[str] | None = None,
) -> RawTitle:
    """Build an adapter title with (optional) external ids."""
    return RawTitle(
        source_id=source_id,
        native_id=native_id,
        title=title,
        alt_titles=list(alt_titles or []),
        authors=list(authors or []),
        year=year,
        chapters_count=chapters_count,
        cover_url=f"https://cdn.example.invalid/{source_id}/{native_id}.jpg",
        extra={"external_ids": dict(external_ids or {})},
    )


async def _upsert(app: Any, raw: RawTitle) -> Any:
    """Ingest one title through the dedup pipeline."""
    async with app.state.database.session() as session:
        return await upsert_title(
            session, raw, settings=app.state.settings, performed_by="test"
        )


# --------------------------------------------------------------------------- #
# Pure functions.
# --------------------------------------------------------------------------- #
def test_normalize_title_folds_kana_punctuation_and_case() -> None:
    """Normalisation is the basis of the fuzzy stage (D-07)."""
    assert normalize_title("カナダ") == normalize_title("かなだ")
    assert normalize_title("One Piece!!") == normalize_title("one   piece")
    assert normalize_title("Двенадцать стульев") == normalize_title("ДВЕНАДЦАТЬ СТУЛЬЕВ")
    assert normalize_title("Café") == normalize_title("Cafe")
    assert normalize_title(None) == ""
    assert normalize_title("") == ""


def test_title_similarity_and_name_similarity() -> None:
    """Similarity helpers behave monotonically."""
    assert name_similarity("Eiichiro Oda", "Eiichiro Oda") == 1.0
    assert name_similarity(None, "x") is None
    left = meta_from_raw(_raw("a", "1", "Solo Leveling"))
    right = meta_from_raw(_raw("b", "2", "Solo Leveling"))
    assert score_pair(left, right)[0] > 0.7
    different = meta_from_raw(_raw("b", "2", "Berserk"))
    assert score_pair(left, different)[0] < score_pair(left, right)[0]


def test_deterministic_match_uses_external_ids() -> None:
    """Stage 1: a shared external identifier means "same title"."""
    left = meta_from_raw(_raw("a", "1", "X", external_ids={"mal": "42"}))
    right = meta_from_raw(_raw("b", "2", "Y", external_ids={"mal": "42"}))
    assert deterministic_match(left, right) == {"mal": "42"}
    other = meta_from_raw(_raw("b", "3", "Y", external_ids={"mal": "43"}))
    assert deterministic_match(left, other) is None


def test_raw_title_exposes_external_ids_in_the_base_model() -> None:
    """QA gap F-3: ``external_ids`` is part of the base adapter contract (section 3).

    It used to live only on the sandbox's ``PluginTitle`` subclass, so any other adapter
    silently lost its identifiers and deterministic dedup degraded to fuzzy matching.
    """
    title = RawTitle(
        source_id="alpha", native_id="1", title="T", external_ids={"mal": "7"}
    )
    assert title.external_ids == {"mal": "7"}
    payload = title.to_dict()
    assert payload["external_ids"] == {"mal": "7"}
    assert RawTitle.from_dict(payload).external_ids == {"mal": "7"}
    # ``extra`` keeps working for v1 adapters that predate the field.
    legacy = RawTitle(source_id="a", native_id="2", title="T", extra={"external_ids": {"mal": "8"}})
    assert RawTitle.from_dict(legacy.to_dict()).external_ids == {"mal": "8"}
    assert RawTitle(source_id="a", native_id="3", title="T").external_ids == {}


async def test_base_field_external_ids_drive_deterministic_dedup(app: Any) -> None:
    """QA gap F-3 (consequence): identifiers on the base field merge deterministically."""
    await _upsert(
        app,
        RawTitle(
            source_id="alpha",
            native_id="t1",
            title="Totally Unrelated Name",
            year=2001,
            external_ids={"mal": "31337"},
        ),
    )
    outcome = await _upsert(
        app,
        RawTitle(
            source_id="beta",
            native_id="t2",
            title="Another Name Entirely",
            year=2020,
            external_ids={"mal": "31337"},
        ),
    )
    # Only the external id matches (titles *and* years differ), so the fuzzy stage could
    # never have reached the auto threshold: this proves the identifiers arrived.
    assert outcome.merged is True
    assert outcome.method == "external_id"
    async with app.state.database.session() as session:
        canonical = await session.get(Title, "alpha:t1")
        assert canonical is not None
        assert canonical.external_ids.get("mal") == "31337"


def test_score_respects_metadata_vetoes() -> None:
    """Contradictory years halve the score so a wrong merge cannot reach the auto band."""
    left = meta_from_raw(_raw("a", "1", "Same", authors=["A"], year=2000, chapters_count=10))
    right = meta_from_raw(_raw("b", "2", "Same", authors=["A"], year=2020, chapters_count=10))
    score, evidence = score_pair(left, right)
    assert evidence["veto"] == "year_gap"
    assert score <= 0.6


# --------------------------------------------------------------------------- #
# Database behaviour.
# --------------------------------------------------------------------------- #
async def test_external_id_merge_is_journaled(app: Any) -> None:
    """Invariant 9: the same ``external_ids`` from two sources auto-merges (D-07)."""
    external = {"mangadex": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", "mal": "777"}
    first = await _upsert(app, _raw("alpha", "t1", "Solo Leveling", external_ids=external))
    assert first.merged is False
    second = await _upsert(
        app,
        _raw("beta", "t9", "Solo Leveling (Novel)", external_ids={"mal": "777"}),
    )
    assert second.merged is True
    assert second.method == "external_id"
    assert second.merge_id is not None

    async with app.state.database.session() as session:
        journal = await session.get(TitleMerge, second.merge_id)
        assert journal is not None
        assert journal.canonical_title_id == "alpha:t1"
        assert journal.merged_title_ids == ["beta:t9"]
        assert journal.reverted_at is None
        absorbed = await session.get(Title, "beta:t9")
        assert absorbed.is_merged is True
        canonical = await session.get(Title, "alpha:t1")
        assert canonical.is_merged is True
        # The union of external ids is kept on the canonical row.
        assert canonical.external_ids["mangadex"] == external["mangadex"]
        assert canonical.external_ids["mal"] == "777"


async def test_merge_and_unmerge_round_trip(app: Any) -> None:
    """Invariant 10: ``unmerge`` restores the pre-merge state."""
    await _upsert(app, _raw("alpha", "t1", "Title", external_ids={"mal": "1"}))
    await _upsert(app, _raw("beta", "t2", "Title", external_ids={"mal": "1"}))
    async with app.state.database.session() as session:
        session.add(
            Chapter(
                id="beta:t2-c1",
                title_id="beta:t2",
                source_id="beta",
                native_id="t2-c1",
                number=1.0,
                fetched_at=utcnow(),
            )
        )
        session.add(
            KnownChapter(
                source_id="beta",
                native_id="t2-c1",
                title_id="beta:t2",
                number=1.0,
                first_seen_at=utcnow(),
            )
        )
    # Merge after the chapter exists, so the journal has something to reverse.
    await _upsert(app, _raw("alpha", "t1", "Title", external_ids={"mal": "1"}))
    async with app.state.database.session() as session:
        canonical = await resolve_canonical(session, "beta:t2")
        family = await merged_family(session, "beta:t2")
        assert {row.id for row in family} == {"alpha:t1", "beta:t2"}
        assert canonical == "alpha:t1"

    async with app.state.database.session() as session:
        journal = await unmerge_titles(session, "alpha:t1", performed_by="test")
        assert journal is not None
        assert journal.reverted_at is not None

    async with app.state.database.session() as session:
        absorbed = await session.get(Title, "beta:t2")
        assert absorbed.is_merged is False
        chapter = await session.get(Chapter, "beta:t2-c1")
        assert chapter.title_id == "beta:t2"
        assert chapter.merged_from_title_id is None
        known = await session.get(KnownChapter, ("beta", "t2-c1"))
        assert known.title_id == "beta:t2"
        remaining = await session.scalars(
            select(TitleMerge).where(TitleMerge.reverted_at.is_(None))
        )
        assert remaining.all() == []


async def test_fuzzy_auto_merge_above_threshold(app: Any) -> None:
    """Identical metadata scores above the auto threshold (0.92) and merges."""
    await _upsert(
        app,
        _raw("alpha", "t1", "Berserk", authors=["Kentaro Miura"], year=1989, chapters_count=380),
    )
    outcome = await _upsert(
        app,
        _raw("beta", "t2", "Berserk", authors=["Kentaro Miura"], year=1989, chapters_count=380),
    )
    assert outcome.merged is True
    assert outcome.method == "fuzzy"
    assert outcome.score is not None and outcome.score >= app.state.settings.dedup_auto_threshold


async def test_fuzzy_review_band_creates_a_candidate(app: Any) -> None:
    """A score between the review and auto thresholds queues a candidate (D-07)."""
    await _upsert(app, _raw("alpha", "t1", "Solo Leveling"))
    outcome = await _upsert(app, _raw("beta", "t2", "Solo Leveling"))
    settings = app.state.settings
    assert outcome.merged is False
    assert outcome.method == "fuzzy_review"
    assert outcome.candidate_id is not None
    assert (
        settings.dedup_review_threshold
        <= (outcome.score or 0)
        < settings.dedup_auto_threshold
    )
    async with app.state.database.session() as session:
        candidate = await session.get(DedupCandidate, outcome.candidate_id)
        assert candidate.status == "pending"
        assert candidate.evidence["components"]["title"] == 1.0


async def test_below_threshold_is_ignored(app: Any) -> None:
    """A low-scoring pair produces neither a merge nor a candidate (D-07 stage 2)."""
    await _upsert(app, _raw("alpha", "t1", "Berserk", authors=["Kentaro Miura"], year=1989))
    outcome = await _upsert(
        app, _raw("beta", "t2", "Berserk Cooking Guide", authors=["Someone Else"], year=2015)
    )
    assert outcome.merged is False
    assert outcome.candidate_id is None
    assert outcome.method == "below_threshold"
    assert (outcome.score or 0) < app.state.settings.dedup_review_threshold


async def test_candidate_accept_and_reject_via_api(client: Any, app: Any) -> None:
    """``/dedup/candidates`` lists the queue and ``resolve`` accepts or rejects."""
    await _upsert(app, _raw("alpha", "t1", "Solo Leveling"))
    outcome = await _upsert(app, _raw("beta", "t2", "Solo Leveling"))
    listing = await client.get("/dedup/candidates")
    assert listing.status_code == 200
    items = listing.json()["items"]
    assert [item["id"] for item in items] == [outcome.candidate_id]

    accepted = await client.post(
        f"/dedup/candidates/{outcome.candidate_id}/resolve", json={"action": "accept"}
    )
    assert accepted.status_code == 200
    body = accepted.json()
    assert body["status"] == "accepted"
    assert body["resolved_at"] is not None

    async with app.state.database.session() as session:
        assert int(
            await session.scalar(select(func.count()).select_from(TitleMerge)) or 0
        ) == 1

    # A second candidate is rejected and stays unmerged.
    await _upsert(app, _raw("gamma", "t3", "Solo Leveling"))
    async with app.state.database.session() as session:
        pending = list(
            (
                await session.scalars(
                    select(DedupCandidate).where(DedupCandidate.status == "pending")
                )
            ).all()
        )
    assert pending, "a new pair should have been queued"
    rejected = await client.post(
        f"/dedup/candidates/{pending[0].id}/resolve", json={"action": "reject"}
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    again = await client.post(
        f"/dedup/candidates/{pending[0].id}/resolve", json={"action": "reject"}
    )
    assert again.status_code == 400


async def test_manual_merge_and_unmerge_endpoints(client: Any, app: Any) -> None:
    """``POST /titles/{id}/merge`` and ``/unmerge`` expose D-07 reversibility."""
    await _upsert(app, _raw("alpha", "t1", "Title A"))
    await _upsert(app, _raw("beta", "t2", "Unrelated Title B"))
    merged = await client.post("/titles/alpha:t1/merge", json={"merge_with": "beta:t2"})
    assert merged.status_code == 200
    merge_id = merged.json()["merge_id"]
    assert merged.json()["merged_title_ids"] == ["beta:t2"]

    sources = await client.get("/titles/alpha:t1/sources")
    assert sources.status_code == 200
    body = sources.json()
    assert set(body["source_ids"]) == {"alpha", "beta"}
    assert body["dedup"]["method"] == "manual"

    unmerged = await client.post(
        "/titles/alpha:t1/unmerge", json={"merge_id": merge_id}
    )
    assert unmerged.status_code == 200
    assert unmerged.json()["reverted"] is True

    after = await client.get("/titles/alpha:t1/sources")
    assert after.json()["source_ids"] == ["alpha"]
    missing = await client.post("/titles/alpha:t1/unmerge", json={})
    assert missing.status_code == 404


async def test_title_sources_of_unknown_title_is_404(client: Any) -> None:
    """The sources endpoint reports an unknown title as ``404``."""
    response = await client.get("/titles/nope:1/sources")
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("title", "expected"),
    [("Solo Leveling", "solo leveling"), ("ナルト", "なると"), ("A  B", "a b")],
)
def test_normalization_examples(title: str, expected: str) -> None:
    """Spot-check the normalization table."""
    assert normalize_title(title) == expected


async def test_upsert_is_idempotent_for_the_same_source(app: Any) -> None:
    """Re-ingesting one title never duplicates the canonical row or ``known_titles``."""
    raw = _raw("alpha", "t1", "Solo Leveling", external_ids={"mal": "5"})
    await _upsert(app, raw)
    second = await _upsert(app, raw)
    assert second.created is False
    async with app.state.database.session() as session:
        assert int(await session.scalar(select(func.count()).select_from(Title)) or 0) == 1
        sources = await title_sources(session, "alpha:t1")
        assert sources.source_ids == ["alpha"]


# --------------------------------------------------------------------------- #
# Regression (QA gap F-1): a repeated crawl must not re-journal the same merge.
# --------------------------------------------------------------------------- #
SHARED_EXTERNAL = {"mangadex": "1a2b3c4d-0000-1111-2222-333344445555", "mal": "4242"}


class _SharedIdCrawlSource(SourceAdapter):
    """Crawlable source whose single title claims the same external ids as its twin."""

    id = "fakebase"
    name = "Fake base"
    capabilities = SourceCapabilities()
    NATIVE_ID = "base-1"
    TITLE = "Shared Crawl Title"

    def _raw(self) -> RawTitle:
        return RawTitle(
            source_id=self.id,
            native_id=self.NATIVE_ID,
            title=self.TITLE,
            authors=["Same Author"],
            year=2020,
            chapters_count=2,
            cover_url=f"https://cdn.example.invalid/{self.id}.jpg",
            updated_at="2026-01-05T18:22:31Z",
            external_ids=dict(SHARED_EXTERNAL),
        )

    async def search(self, query: Any) -> SearchResult:
        """Not used by the crawler."""
        return SearchResult(items=[], total=0)

    async def latest(self, page: int = 1) -> list[RawTitle]:
        """One title on page 1."""
        return [self._raw()] if page == 1 else []

    async def new_titles(self, page: int = 1) -> list[RawTitle]:
        """One title on page 1."""
        return [self._raw()] if page == 1 else []

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        """Two chapters, identical on both sources."""
        items = [
            RawChapter(
                source_id=self.id,
                native_id=f"{self.NATIVE_ID}-c{number}",
                title_native_id=title_native_id,
                number=float(number),
                language="en",
                pages_count=2,
            )
            for number in (1, 2)
        ]
        return ChapterList(items=items, total=len(items), page=page, page_size=page_size)

    async def get_pages(self, chapter_native_id: str) -> list[Any]:
        """No page payload is needed for the dedup path."""
        return []


class FakeBetaSource(_SharedIdCrawlSource):
    """Source ``fakebeta``."""

    id = "fakebeta"
    name = "Fake beta"
    NATIVE_ID = "beta-1"


class FakeGammaSource(_SharedIdCrawlSource):
    """Source ``fakegamma``."""

    id = "fakegamma"
    name = "Fake gamma"
    NATIVE_ID = "gamma-1"


async def _crawl(app: Any, *, triggered_by: str) -> Any:
    """Run one pass over both fake sources."""
    return await run_update_pass(
        database=app.state.database,
        registry=app.state.registry,
        settings=app.state.settings,
        adapter_ids=["fakebeta", "fakegamma"],
        triggered_by=triggered_by,
    )


async def _merge_stats(app: Any) -> tuple[int, int, dict[str, str]]:
    """``(active journals, known_titles, {title id -> canonical})`` for the key ids."""
    async with app.state.database.session() as session:
        journals = int(
            await session.scalar(
                select(func.count())
                .select_from(TitleMerge)
                .where(TitleMerge.reverted_at.is_(None))
            )
            or 0
        )
        from app.db.models_v2 import KnownTitle

        known = int(await session.scalar(select(func.count()).select_from(KnownTitle)) or 0)
        canonical = {
            f"{source}:{native_id}": await resolve_canonical(session, f"{source}:{native_id}")
            for source, native_id in (("fakebeta", "beta-1"), ("fakegamma", "gamma-1"))
        }
    return journals, known, canonical


async def test_repeated_crawl_keeps_one_merge_journal(app: Any) -> None:
    """QA gap F-1: N crawls create exactly one journal, the canonical never flips.

    Before the fix pass 2 added a *mutually inverse* journal
    (``canonical=gamma-1, merged=[beta-1]``), so after two passes ``unmerge`` could not
    restore the original state any more.
    """
    app.state.registry.register(FakeBetaSource(settings=app.state.settings))
    app.state.registry.register(FakeGammaSource(settings=app.state.settings))
    # Subscribe so chapters are ingested too: unmerge must restore their title_id.
    from app.db.models_v2 import Subscription
    from app.services.sync import ensure_local_user

    async with app.state.database.session() as session:
        await ensure_local_user(session, "u_local")
        session.add(
            Subscription(
                profile_id="u_local",
                title_id="fakebeta:beta-1",
                notify_mode="new_chapters",
                chapters_filter={},
            )
        )

    seen: list[tuple[int, int, dict[str, str]]] = []
    for index in range(3):
        result = await _crawl(app, triggered_by=f"pass-{index + 1}")
        assert result.status == "completed"
        if index:
            assert result.new_titles == 0, "a repeated crawl creates no new titles"
            assert result.new_chapters == 0
        seen.append(await _merge_stats(app))

    journals = [item[0] for item in seen]
    assert journals == [1, 1, 1], f"expected one journal per pass, got {journals}"
    assert [item[1] for item in seen] == [2, 2, 2], "known_titles must stay stable"
    canonical_per_pass = [item[2] for item in seen]
    assert canonical_per_pass[0] == canonical_per_pass[1] == canonical_per_pass[2]
    canonical_id = canonical_per_pass[0]["fakebeta:beta-1"]
    assert canonical_per_pass[0]["fakegamma:gamma-1"] == canonical_id

    async with app.state.database.session() as session:
        assert int(await session.scalar(select(func.count()).select_from(Title)) or 0) == 2
        # The subscription matches the merged title, so both sources contribute their
        # chapters (2 + 2) to the same canonical title.
        assert int(
            await session.scalar(select(func.count()).select_from(KnownChapter)) or 0
        ) == 4

    # --- unmerge after three crawls restores the pre-merge state ------------------
    async with app.state.database.session() as session:
        journal = await unmerge_titles(session, canonical_id, performed_by="test")
        assert journal is not None
        assert journal.reverted_at is not None

    async with app.state.database.session() as session:
        beta = await session.get(Title, "fakebeta:beta-1")
        gamma = await session.get(Title, "fakegamma:gamma-1")
        assert beta.is_merged is False
        assert gamma.is_merged is False
        from app.db.models_v2 import KnownTitle

        rows = {
            (row.source_id, row.native_id): row.title_id
            for row in (await session.scalars(select(KnownTitle))).all()
        }
        assert rows[("fakebeta", "beta-1")] == "fakebeta:beta-1"
        assert rows[("fakegamma", "gamma-1")] == "fakegamma:gamma-1"
        chapters = {
            row.id: row.title_id
            for row in (await session.scalars(select(Chapter))).all()
        }
        known_chapters = {
            (row.source_id, row.native_id): row.title_id
            for row in (await session.scalars(select(KnownChapter))).all()
        }
        assert chapters["fakebeta:beta-1-c1"] == "fakebeta:beta-1"
        assert chapters["fakebeta:beta-1-c2"] == "fakebeta:beta-1"
        assert known_chapters[("fakebeta", "beta-1-c1")] == "fakebeta:beta-1"
        assert await resolve_canonical(session, "fakegamma:gamma-1") == "fakegamma:gamma-1"

    # --- and a further crawl may merge them again (exactly one journal) -----------
    await _crawl(app, triggered_by="pass-4")
    journals_after, known_after, canonical_after = await _merge_stats(app)
    assert journals_after == 1
    assert known_after == 2
    assert canonical_after["fakebeta:beta-1"] == canonical_after["fakegamma:gamma-1"]
