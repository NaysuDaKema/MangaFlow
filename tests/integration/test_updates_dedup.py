"""Update worker and title deduplication (CONTRACTS.md 6, 8; D-07, D-10).

* ``POST /updates/refresh`` grows ``known_titles``/``known_chapters`` and emits
  ``update_events``; a **second** pass adds nothing (invariant 8);
* one ``external_ids`` from two sources produces exactly one canonical title plus a
  ``title_merges`` row (invariant 9); ``unmerge`` restores the previous state
  (invariant 10).
"""

from __future__ import annotations

from typing import Any

import httpx
from app.db.models_v2 import KnownChapter, KnownTitle, Title, TitleMerge, UpdateEvent
from fakes import fetch_rows, install_fake_sources, run_refresh, table_count
from sqlalchemy import select


async def test_updates_refresh_grows_known_tables_and_a_second_pass_adds_nothing(
    update_app: Any, update_client: httpx.AsyncClient
) -> None:
    """Criterion 7 + invariant 8 over the real API and the real crawl service."""
    subscribed = await update_client.post(
        "/subscriptions", json={"title_id": "fakebeta:beta-1", "notify_mode": "new_chapters"}
    )
    assert subscribed.status_code == 201, subscribed.text

    first = await run_refresh(update_client)
    assert first["status"] == "completed", first
    assert first["new_titles"] == 2, first
    assert first["new_chapters"] == 1, first
    assert first["sources_ok"] == 1 and first["sources_failed"] == 0, first

    assert await table_count(update_app, KnownTitle) == 2
    assert await table_count(update_app, KnownChapter) == 1
    # One "chapter" event for the subscribed title, one "title" event for the other
    # newly seen title (CONTRACTS.md 6.4).
    assert await table_count(update_app, UpdateEvent) == 2

    feed = await update_client.get("/updates")
    assert feed.status_code == 200, feed.text
    entries = feed.json()["items"]
    assert {entry["kind"] for entry in entries} == {"chapter", "title"}
    chapter_entry = next(entry for entry in entries if entry["kind"] == "chapter")
    assert chapter_entry["chapter_id"] == "fakebeta:beta-1-c1"
    assert chapter_entry["title_name"] == "Shared Saga"

    acknowledged = await update_client.post("/updates/ack", json={"all": True})
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json()["acknowledged"] == 2

    second = await run_refresh(update_client)
    assert second["status"] == "completed", second
    assert second["new_titles"] == 0, second
    assert second["new_chapters"] == 0, second

    assert await table_count(update_app, KnownTitle) == 2
    assert await table_count(update_app, KnownChapter) == 1
    assert await table_count(update_app, UpdateEvent) == 2
    assert await table_count(update_app, Title) == 2
    assert await table_count(update_app, TitleMerge) == 0

    rows = await fetch_rows(update_app, select(KnownChapter))
    assert {row.source_id for row in rows} == {"fakebeta"}
    assert rows[0].is_new is True  # first_seen_at/is_new are never rewritten
    assert rows[0].title_id == "fakebeta:beta-1"


async def test_two_sources_with_the_same_external_id_merge_and_unmerge(
    make_app: Any, page_server: Any, open_client: Any
) -> None:
    """Invariants 9 and 10 after a single crawl pass."""
    application = await make_app(MANGAFLOW_UPDATE_ENABLED="true")
    install_fake_sources(application, page_server, catalog=False, shared_crawl=True)
    client = await open_client(application)

    job = await run_refresh(client)
    assert job["status"] == "completed", job
    assert job["new_titles"] == 3, job  # beta-1, beta-2, gamma-1

    merges = list((await _collect(application, select(TitleMerge))).values())
    assert len(merges) == 1, merges
    journal = merges[0]
    assert journal.method == "external_id"
    assert journal.canonical_title_id == "fakebeta:beta-1"
    assert journal.merged_title_ids == ["fakegamma:gamma-1"]
    assert journal.reverted_at is None

    titles = list((await _collect(application, select(Title))).values())
    assert len(titles) == 3  # every row is kept; one of them is absorbed
    # ``is_merged`` means "this row takes part in a merge" (app/services/dedup.py), so
    # both the canonical target and the absorbed row carry it. The canonical row is the
    # one named by the journal.
    assert {row.id for row in titles if row.is_merged} == {
        "fakebeta:beta-1",
        "fakegamma:gamma-1",
    }
    assert {row.id for row in titles if not row.is_merged} == {"fakebeta:beta-2"}

    sources = await client.get("/titles/fakebeta:beta-1/sources")
    assert sources.status_code == 200, sources.text
    source_ids = {item["source_id"] for item in sources.json()["items"]}
    assert source_ids == {"fakebeta", "fakegamma"}

    unmerged = await client.post(
        "/titles/fakebeta:beta-1/unmerge", json={"performed_by": "integration"}
    )
    assert unmerged.status_code == 200, unmerged.text
    assert unmerged.json()["reverted"] is True

    after = list((await _collect(application, select(Title))).values())
    assert {row.id for row in after if not row.is_merged} == {
        "fakebeta:beta-1",
        "fakebeta:beta-2",
        "fakegamma:gamma-1",
    }
    assert not any(row.is_merged for row in after)
    journals = list((await _collect(application, select(TitleMerge))).values())
    assert journals[0].reverted_at is not None
    assert await _canonical_of(application, "fakegamma:gamma-1") == "fakegamma:gamma-1"

    # The two titles are separate again and can be merged back manually.
    merged = await client.post(
        "/titles/fakebeta:beta-1/merge", json={"merge_with": "fakegamma:gamma-1"}
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["method"] == "manual"
    remade = list((await _collect(application, select(Title))).values())
    assert {row.id for row in remade if row.is_merged} == {
        "fakebeta:beta-1",
        "fakegamma:gamma-1",
    }


async def test_a_repeated_crawl_keeps_known_rows_and_the_merged_view_stable(
    make_app: Any, page_server: Any, open_client: Any
) -> None:
    """Invariant 8 for the deduplicating case: a second pass adds no new rows.

    F-1 is closed, so the merge journal count is asserted too: a repeat pass must not add
    a second journal, and the canonical owner of the family is stable
    (``tests/integration/test_findings_verification.py`` records the per-pass numbers).
    """
    application = await make_app(MANGAFLOW_UPDATE_ENABLED="true")
    install_fake_sources(application, page_server, catalog=False, shared_crawl=True)
    client = await open_client(application)

    first = await run_refresh(client)
    assert first["status"] == "completed", first
    known_titles = await table_count(application, KnownTitle)
    known_chapters = await table_count(application, KnownChapter)
    titles = await table_count(application, Title)
    # No subscriptions in this scenario, so no chapters are ingested (CONTRACTS.md 6.2d).
    assert (known_titles, known_chapters, titles) == (3, 0, 3)

    second = await run_refresh(client)
    assert second["status"] == "completed", second
    assert second["new_titles"] == 0, second
    assert second["new_chapters"] == 0, second
    assert await table_count(application, KnownTitle) == known_titles
    assert await table_count(application, KnownChapter) == known_chapters
    assert await table_count(application, Title) == titles
    assert await table_count(application, TitleMerge) == 1

    rows = list((await _collect(application, select(Title))).values())
    assert {row.id for row in rows if row.is_merged} == {
        "fakebeta:beta-1",
        "fakegamma:gamma-1",
    }
    for title_id in ("fakebeta:beta-1", "fakegamma:gamma-1"):
        response = await client.get(f"/titles/{title_id}/sources")
        assert response.status_code == 200, response.text
        assert {item["source_id"] for item in response.json()["items"]} == {
            "fakebeta",
            "fakegamma",
        }


async def _canonical_of(application: Any, title_id: str) -> str:
    """Canonical id of a merged family, resolved through the read-side helper."""
    from app.services.title_view import resolve_canonical

    async with application.state.database.session() as session:
        return await resolve_canonical(session, title_id)


async def _collect(application: Any, statement: Any) -> dict[Any, Any]:
    """Run a ``select()`` and key the rows by their ``id`` column."""
    async with application.state.database.session() as session:
        rows = list((await session.scalars(statement)).all())
    return {row.id: row for row in rows}
