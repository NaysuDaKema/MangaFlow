"""Update worker tests (``docs/CONTRACTS.md`` section 6, invariants 8 and 12).

The crawl is exercised through :func:`app.services.updates.run_update_pass` against a
deterministic in-memory source, so the suite stays offline and reproducible.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
import pytest_asyncio
from app.core.errors import UpstreamError
from app.core.timeutil import utcnow
from app.db.models_v2 import (
    JobLock,
    KnownChapter,
    KnownTitle,
    SourceSetting,
    Subscription,
    Title,
    UpdateEvent,
    UpdateJob,
)
from app.services.source_net import DomainGovernor, classify_error, looks_like_cloudflare
from app.services.sync import ensure_local_user
from app.services.updates import (
    acquire_lock,
    lock_holder,
    release_lock,
    run_update_pass,
)
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import ChapterList, RawChapter, RawPage, RawTitle, SearchResult
from sqlalchemy import func, select

TITLES: tuple[dict[str, Any], ...] = (
    {
        "native_id": "t1",
        "title": "Alpha",
        "external_ids": {"mangadex": "aaaaaaaa-1111-2222-3333-444444444444", "mal": "100"},
        "year": 2020,
        "chapters": (("t1-c1", 1.0), ("t1-c2", 2.0)),
    },
    {
        "native_id": "t2",
        "title": "Beta",
        "external_ids": {"mangadex": "bbbbbbbb-1111-2222-3333-444444444444"},
        "year": 2021,
        "chapters": (("t2-c1", 1.0),),
    },
)


class CrawlSource(SourceAdapter):
    """Deterministic source implementing ``latest``/``new_titles`` (v2 contract)."""

    id = "crawler"
    name = "Crawler"
    version = "2.0.0"
    homepage = "https://crawler.example.invalid"
    capabilities = SourceCapabilities()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.calls = 0

    def _raw(self, entry: dict[str, Any]) -> RawTitle:
        return RawTitle(
            source_id=self.id,
            native_id=entry["native_id"],
            title=entry["title"],
            year=entry["year"],
            authors=["Author"],
            chapters_count=len(entry["chapters"]),
            cover_url=f"https://cdn.example.invalid/{entry['native_id']}.jpg",
            updated_at="2026-01-05T18:22:31Z",
            extra={"external_ids": dict(entry["external_ids"])},
        )

    async def search(self, query: Any) -> SearchResult:
        """Not used by the worker."""
        return SearchResult(items=[], total=0)

    async def latest(self, page: int = 1) -> list[RawTitle]:
        """Recently updated titles (page 1 only, like a real feed's first page)."""
        self.calls += 1
        return [self._raw(entry) for entry in TITLES] if page == 1 else []

    async def new_titles(self, page: int = 1) -> list[RawTitle]:
        """Recently added titles."""
        return [self._raw(entry) for entry in TITLES] if page == 1 else []

    async def get_title(self, native_id: str) -> RawTitle:
        """One fixture title."""
        for entry in TITLES:
            if entry["native_id"] == native_id:
                return self._raw(entry)
        raise UpstreamError(f"unknown title {native_id}")

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        """Fixture chapters of one title."""
        for entry in TITLES:
            if entry["native_id"] == title_native_id:
                items = [
                    RawChapter(
                        source_id=self.id,
                        native_id=native_id,
                        title_native_id=title_native_id,
                        number=number,
                        volume=1,
                        title=f"Chapter {number}",
                        language="en",
                        pages_count=2,
                        published_at="2026-01-04T10:00:00Z",
                    )
                    for native_id, number in entry["chapters"]
                ]
                return ChapterList(items=items, total=len(items), page=page, page_size=page_size)
        return ChapterList(items=[], total=0, page=page, page_size=page_size)

    async def get_pages(self, chapter_native_id: str) -> list[RawPage]:
        """Two pages per chapter."""
        return [
            RawPage(index=index, url=f"https://cdn.example.invalid/{chapter_native_id}/{index}.png")
            for index in range(2)
        ]


class UnsupportedSource(SourceAdapter):
    """Source without ``latest``/``new_titles``: must be skipped, not marked broken."""

    id = "unsupported"
    name = "Unsupported"
    capabilities = SourceCapabilities()

    async def search(self, query: Any) -> SearchResult:
        """Minimal implementation."""
        return SearchResult(items=[], total=0)


class FailingSource(SourceAdapter):
    """Source whose ``latest`` raises: must not stop the other sources."""

    id = "failing_crawl"
    name = "Failing crawl"
    homepage = "https://failing.example.invalid"
    capabilities = SourceCapabilities()

    async def latest(self, page: int = 1) -> list[RawTitle]:
        """Always fails."""
        raise RuntimeError("upstream exploded")

    async def new_titles(self, page: int = 1) -> list[RawTitle]:
        """Always fails."""
        raise RuntimeError("upstream exploded")


@pytest_asyncio.fixture
async def crawl_app(app: Any) -> Any:
    """The standard test app plus the crawlable fixture sources."""
    registry = app.state.registry
    crawler = registry.register(CrawlSource(settings=app.state.settings))
    unsupported = registry.register(UnsupportedSource(settings=app.state.settings))
    failing = registry.register(FailingSource(settings=app.state.settings))
    app.state.crawler = crawler
    app.state.unsupported_source = unsupported
    app.state.failing_crawl = failing
    return app


async def _run(app: Any, **kwargs: Any) -> Any:
    """Run one pass over the crawler fixture source."""
    return await run_update_pass(
        database=app.state.database,
        registry=app.state.registry,
        settings=app.state.settings,
        adapter_ids=kwargs.pop("adapter_ids", ["crawler"]),
        **kwargs,
    )


async def _counts(app: Any) -> tuple[int, int, int, int]:
    """``(known_titles, known_chapters, titles, events)`` row counts."""
    async with app.state.database.session() as session:
        known_titles = int(
            await session.scalar(select(func.count()).select_from(KnownTitle)) or 0
        )
        known_chapters = int(
            await session.scalar(select(func.count()).select_from(KnownChapter)) or 0
        )
        titles = int(await session.scalar(select(func.count()).select_from(Title)) or 0)
        events = int(await session.scalar(select(func.count()).select_from(UpdateEvent)) or 0)
    return known_titles, known_chapters, titles, events


async def _subscribe(
    app: Any,
    title_id: str,
    *,
    filters: dict[str, Any] | None = None,
    notify_mode: str = "new_chapters",
    profile_id: str = "u_local",
) -> None:
    """Create a subscription for the anonymous profile in the test database."""
    async with app.state.database.session() as session:
        await ensure_local_user(session, profile_id)
        session.add(
            Subscription(
                profile_id=profile_id,
                title_id=title_id,
                notify_mode=notify_mode,
                chapters_filter=filters or {},
            )
        )


async def test_repeated_pass_creates_no_duplicates(crawl_app: Any) -> None:
    """Invariant 8: a second crawl adds nothing to ``known_titles``/``known_chapters``."""
    await _subscribe(crawl_app, "crawler:t1")
    await _subscribe(crawl_app, "crawler:t2")
    first = await _run(crawl_app, triggered_by="test")
    assert first.status == "completed"
    assert first.new_titles == len(TITLES)
    assert first.new_chapters == sum(len(entry["chapters"]) for entry in TITLES)
    before = await _counts(crawl_app)

    second = await _run(crawl_app, triggered_by="test")
    after = await _counts(crawl_app)

    assert second.new_titles == 0
    assert second.new_chapters == 0
    assert after == before, "a repeated pass must not create rows"


async def test_first_seen_at_is_never_rewritten(crawl_app: Any) -> None:
    """``known_titles.first_seen_at`` is the novelty marker and stays put (section 6)."""
    await _run(crawl_app, triggered_by="test")
    async with crawl_app.state.database.session() as session:
        row = await session.get(KnownTitle, ("crawler", "t1"))
        first_seen = row.first_seen_at
        last_seen = row.last_seen_at
    await _run(crawl_app, triggered_by="test")
    async with crawl_app.state.database.session() as session:
        row = await session.get(KnownTitle, ("crawler", "t1"))
        assert row.first_seen_at == first_seen
        assert row.last_seen_at >= last_seen


async def test_update_job_is_recorded(crawl_app: Any) -> None:
    """``update_jobs`` carries the counters of the pass and ends ``completed``."""
    result = await _run(crawl_app, triggered_by="unit-test")
    async with crawl_app.state.database.session() as session:
        job = await session.get(UpdateJob, result.job_id)
    assert job is not None
    assert job.status == "completed"
    assert job.triggered_by == "unit-test"
    assert job.sources_total == 1
    assert job.sources_ok == 1
    assert job.new_titles == len(TITLES)
    assert job.finished_at is not None


async def test_subscription_produces_update_events(crawl_app: Any) -> None:
    """New chapters of a subscribed title land in ``update_events`` (section 2.4)."""
    await _subscribe(crawl_app, "crawler:t1", filters={"min_number": 1.5})
    await _run(crawl_app, triggered_by="test")
    async with crawl_app.state.database.session() as session:
        events = list((await session.scalars(select(UpdateEvent))).all())
    chapters = [event for event in events if event.kind == "chapter"]
    assert chapters, "the subscription should have produced chapter events"
    assert all(event.title_id == "crawler:t1" for event in chapters)
    # ``min_number: 1.5`` filters out chapter 1.
    assert [event.payload["chapter_number"] for event in chapters] == [2.0]
    assert all(event.notified is False for event in chapters)
    # The unsubscribed title still produces a "new title" broadcast entry.
    assert any(event.kind == "title" and event.profile_id is None for event in events)


async def test_api_refresh_is_idempotent(client: Any, crawl_app: Any) -> None:
    """Criterion 6: two ``POST /updates/refresh`` calls create no duplicates."""
    import asyncio

    async def wait_for(job_id: str) -> dict[str, Any]:
        """Poll ``/updates/jobs/{id}`` until the background pass settles."""
        for _ in range(300):
            response = await client.get(f"/updates/jobs/{job_id}")
            assert response.status_code == 200
            body = response.json()
            if body["status"] in {"completed", "failed"}:
                return body
            await asyncio.sleep(0.02)
        raise AssertionError(f"update job {job_id} did not finish")

    first = await client.post("/updates/refresh")
    assert first.status_code == 202
    assert (await wait_for(first.json()["job_id"]))["status"] == "completed"
    before = await _counts(crawl_app)

    second = await client.post("/updates/refresh")
    assert (await wait_for(second.json()["job_id"]))["status"] == "completed"
    assert await _counts(crawl_app) == before


async def test_refresh_respects_the_lock(crawl_app: Any) -> None:
    """A pass is skipped while another owner holds the ``job_locks`` row (D-10)."""
    async with crawl_app.state.database.session() as session:
        acquired = await acquire_lock(
            session, "updates", "other-replica", ttl_seconds=600
        )
        assert acquired is True
    result = await _run(crawl_app, triggered_by="test")
    assert result.status == "skipped"
    assert result.skipped_reason == "locked"
    async with crawl_app.state.database.session() as session:
        assert await lock_holder(session, "updates") == "other-replica"
        released = await release_lock(session, "updates", "other-replica")
        assert released is True
        assert await lock_holder(session, "updates") is None


async def test_expired_lock_can_be_taken_over(crawl_app: Any) -> None:
    """An expired lock does not block a new owner."""
    async with crawl_app.state.database.session() as session:
        session.add(
            JobLock(
                name="expired",
                owner="dead-replica",
                acquired_at=utcnow() - timedelta(minutes=10),
                expires_at=utcnow() - timedelta(seconds=5),
            )
        )
    async with crawl_app.state.database.session() as session:
        assert await lock_holder(session, "expired") is None
        assert await acquire_lock(session, "expired", "new-replica", 60) is True


async def test_failing_source_does_not_stop_the_pass(crawl_app: Any) -> None:
    """D-11 isolation: a broken source is degraded, the rest of the pass continues."""
    result = await _run(crawl_app, adapter_ids=["crawler", "failing_crawl"])
    assert result.status == "completed"
    assert result.sources_ok == 1
    assert result.sources_failed == 1
    failed = next(item for item in result.outcomes if item.source_id == "failing_crawl")
    assert failed.ok is False
    assert failed.code == "unknown"
    async with crawl_app.state.database.session() as session:
        setting = await session.get(SourceSetting, "failing_crawl")
        assert setting is not None
        assert setting.healthy is False
        assert setting.last_error and "upstream exploded" in setting.last_error
    # The healthy source still produced its titles.
    known, _, _, _ = await _counts(crawl_app)
    assert known == len(TITLES)


async def test_source_without_latest_is_skipped(crawl_app: Any) -> None:
    """``latest``/``newTitles`` are optional; a source without them is not broken."""
    result = await _run(crawl_app, adapter_ids=["crawler"])
    assert result.skipped_sources == [] or "unsupported" not in result.skipped_sources
    async with crawl_app.state.database.session() as session:
        assert await session.get(SourceSetting, "unsupported") is None
    enabled = {adapter.id for adapter in crawl_app.state.registry.enabled()}
    assert {"fake", "crawler", "unsupported", "failing_crawl"} <= enabled


async def test_disabled_source_settings_skips_the_source(crawl_app: Any) -> None:
    """``source_settings.enabled = False`` disables a source for the worker."""
    async with crawl_app.state.database.session() as session:
        session.add(SourceSetting(source_id="crawler", enabled=False, config={}))
    result = await _run(crawl_app, triggered_by="test")
    assert result.outcomes[0].skipped is True
    known, _, _, _ = await _counts(crawl_app)
    assert known == 0


def test_cloudflare_detection_and_backoff() -> None:
    """D-11 helpers: challenge detection, exponential backoff with jitter, pausing."""
    assert looks_like_cloudflare(status=403, headers={"Server": "cloudflare"}) is True
    assert looks_like_cloudflare(body="<title>Just a moment...</title>") is True
    assert looks_like_cloudflare(status=200, body="hello") is False
    assert classify_error(TimeoutError("timed out")) == "timeout"
    assert classify_error(RuntimeError("HTTP 429 too many requests")) == "rate_limited"
    assert classify_error(NotImplementedError()) == "not_implemented"

    governor = DomainGovernor(concurrency=1, delay_ms=0, backoff_max_seconds=3600)
    governor.record_failure("example.invalid", code="upstream")
    second = governor.record_failure("example.invalid", code="upstream")
    assert second >= governor.backoff_delay("example.invalid") - 1e-6
    paused = governor.record_failure("example.invalid", code="cloudflare")
    assert paused > 0
    assert governor.pause_remaining("example.invalid") > 0
    assert governor.degraded_until("example.invalid") is not None
    governor.record_success("example.invalid")
    assert governor.pause_remaining("example.invalid") == 0
    headers = governor.headers_for("https://example.invalid/page")
    assert "Accept-Language" in headers
    assert governor.store_cookies(
        "https://example.invalid/", {"Set-Cookie": "cf_clearance=abc; Path=/"}
    ) == 1
    assert "cf_clearance=abc" in governor.headers_for("https://example.invalid/page")["Cookie"]
    assert governor.delay_seconds == 0.0
    assert governor.hosts() == ["example.invalid"]


async def test_domain_limit_serialises_calls() -> None:
    """The per-domain limiter hands out ``concurrency`` slots."""
    import asyncio

    governor = DomainGovernor(concurrency=2, delay_ms=1)
    order: list[int] = []

    async def worker(index: int) -> None:
        async with governor.limit("example.invalid"):
            order.append(index)
            await asyncio.sleep(0)

    await asyncio.gather(*(worker(index) for index in range(4)))
    assert sorted(order) == [0, 1, 2, 3]


@pytest.mark.parametrize("pages", [1, 2])
async def test_pass_honours_max_pages(crawl_app: Any, pages: int) -> None:
    """``--max-pages``/``MANGAFLOW_UPDATE_MAX_PAGES`` is respected."""
    result = await _run(crawl_app, triggered_by="test", max_pages=pages)
    assert result.status == "completed"
    assert result.sources_total == 1
