"""v2 read-side endpoints: similar titles, per-series reader settings and the glossary.

Covers ``docs/CONTRACTS.md`` sections 1.2 (``/titles/{id}/similar``), 1.4
(``/titles/{id}/glossary``) and 2.7 (``/library/settings/per-series/{title_id}``).
"""

from __future__ import annotations

from typing import Any

import pytest
from app.core.timeutil import utcnow
from app.db.models_v2 import ReaderSettings, Title
from app.services.dedup import upsert_title
from app.sources.models import RawTitle
from sqlalchemy import select

PER_SERIES = "/library/settings/per-series/merged:8f14e45f"


def _raw(
    source_id: str,
    native_id: str,
    title: str,
    *,
    genres: list[str] | None = None,
    content_type: str | None = "manga",
    year: int | None = None,
    rating: float | None = None,
    external_ids: dict[str, str] | None = None,
) -> RawTitle:
    """Build an adapter title for the canonical catalog."""
    return RawTitle(
        source_id=source_id,
        native_id=native_id,
        title=title,
        type=content_type,
        genres=list(genres or []),
        year=year,
        rating=rating,
        cover_url=f"https://cdn.example.invalid/{native_id}.jpg",
        extra={"external_ids": dict(external_ids or {})},
    )


async def _seed(app: Any) -> None:
    """Fill the canonical catalog with a small, deterministic set of titles."""
    async with app.state.database.session() as session:
        await upsert_title(
            session,
            _raw("alpha", "base", "Base Title", genres=["action", "drama"], year=2020,
                 rating=8.0, external_ids={"mal": "1"}),
            settings=app.state.settings,
        )
        await upsert_title(
            session,
            _raw("beta", "close", "Close Match", genres=["action", "drama"], year=2021,
                 rating=8.4, external_ids={"mal": "2"}),
            settings=app.state.settings,
        )
        await upsert_title(
            session,
            _raw("beta", "far", "Far Away", genres=["cooking"], content_type="manhwa",
                 year=2010, rating=4.0, external_ids={"mal": "3"}),
            settings=app.state.settings,
        )


# --------------------------------------------------------------------------- #
# GET /titles/{title_id}/similar
# --------------------------------------------------------------------------- #
async def test_similar_returns_the_closest_titles_first(client: Any, app: Any) -> None:
    """Similar titles are ranked by genre overlap, type, year and rating."""
    await _seed(app)
    response = await client.get("/titles/alpha:base/similar")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == ["beta:close"]
    assert body["items"][0]["source_ids"] == ["beta"]
    assert body["page"] == 1 and body["has_more"] is False


async def test_similar_is_an_empty_page_for_unknown_or_uncomparable_titles(
    client: Any, app: Any
) -> None:
    """No data means an empty page, never ``404`` (section 1.2)."""
    await _seed(app)
    unknown = await client.get("/titles/nope:missing/similar")
    assert unknown.status_code == 200
    assert unknown.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 24,
        "has_more": False,
    }

    # A title without genres/type/year has nothing to compare with.
    async with app.state.database.session() as session:
        await upsert_title(
            session,
            RawTitle(source_id="alpha", native_id="bare", title="Bare"),
            settings=app.state.settings,
        )
    bare = await client.get("/titles/alpha:bare/similar")
    assert bare.status_code == 200
    assert bare.json()["items"] == []


async def test_similar_paginates(client: Any, app: Any) -> None:
    """The endpoint paginates like the rest of the catalog."""
    async with app.state.database.session() as session:
        await upsert_title(
            session,
            _raw("alpha", "base", "Base", genres=["action"], year=2020),
            settings=app.state.settings,
        )
        for index in range(5):
            await upsert_title(
                session,
                _raw("beta", f"n{index}", f"Neighbour {index}", genres=["action"],
                     year=2020 + index),
                settings=app.state.settings,
            )
    first = await client.get("/titles/alpha:base/similar", params={"page_size": 2})
    assert first.status_code == 200
    assert len(first.json()["items"]) == 2
    assert first.json()["total"] == 5
    assert first.json()["has_more"] is True
    second = await client.get(
        "/titles/alpha:base/similar", params={"page": 3, "page_size": 2}
    )
    assert len(second.json()["items"]) == 1
    assert second.json()["has_more"] is False


# --------------------------------------------------------------------------- #
# /library/settings/per-series/{title_id}
# --------------------------------------------------------------------------- #
async def test_per_series_defaults_to_nulls_not_404(client: Any) -> None:
    """Contract 2.7: no saved settings → every field ``null``, status ``200``."""
    response = await client.get(PER_SERIES)
    assert response.status_code == 200
    assert response.json() == {
        "title_id": "merged:8f14e45f",
        "mode": None,
        "fit": None,
        "brightness": None,
        "rtl": None,
        "preload_count": None,
        "updated_at": None,
    }


async def test_per_series_put_and_get_round_trip(client: Any, app: Any) -> None:
    """A partial ``PUT`` is stored and returned by the following ``GET``."""
    saved = await client.put(
        PER_SERIES,
        json={"mode": "webtoon", "fit": "width", "brightness": 0.8, "rtl": True,
              "preload_count": 3},
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["title_id"] == "merged:8f14e45f"
    assert body["mode"] == "webtoon"
    assert body["fit"] == "width"
    assert body["brightness"] == 0.8
    assert body["rtl"] is True
    assert body["preload_count"] == 3
    assert body["updated_at"] is not None

    fetched = await client.get(PER_SERIES)
    assert fetched.json() == body

    async with app.state.database.session() as session:
        row = await session.scalar(select(ReaderSettings))
        assert row is not None
        assert (row.profile_id, row.title_id) == ("u_local", "merged:8f14e45f")


async def test_per_series_partial_put_clears_omitted_fields(client: Any) -> None:
    """A partial body is a full override: omitted fields become ``null`` (inherit)."""
    await client.put(PER_SERIES, json={"mode": "paged", "preload_count": 5})
    updated = await client.put(PER_SERIES, json={"fit": "screen"})
    body = updated.json()
    assert body["fit"] == "screen"
    assert body["mode"] is None
    assert body["preload_count"] is None


async def test_per_series_rejects_unknown_values(client: Any) -> None:
    """``mode``/``fit`` are closed enums from section 2.7."""
    bad_mode = await client.put(PER_SERIES, json={"mode": "scroll"})
    assert bad_mode.status_code == 422
    bad_fit = await client.put(PER_SERIES, json={"fit": "diagonal"})
    assert bad_fit.status_code == 422


@pytest.mark.parametrize("second_profile", [True, False])
async def test_per_series_is_scoped_to_the_profile(client: Any, second_profile: bool) -> None:
    """One profile never sees another profile's reader settings."""
    await client.put(PER_SERIES, json={"mode": "webtoon"})
    if not second_profile:
        assert (await client.get(PER_SERIES)).json()["mode"] == "webtoon"
        return
    token = await client.post("/auth/local", json={"device_id": "device-reader"})
    headers = {"Authorization": f"Bearer {token.json()['token']}"}
    other = await client.get(PER_SERIES, headers=headers)
    assert other.status_code == 200
    assert other.json()["mode"] is None


# --------------------------------------------------------------------------- #
# /titles/{title_id}/glossary
# --------------------------------------------------------------------------- #
async def test_glossary_round_trip(client: Any) -> None:
    """The glossary is replaced atomically and read back sorted."""
    empty = await client.get("/titles/merged:8f14e45f/glossary")
    assert empty.status_code == 200
    assert empty.json() == {"title_id": "merged:8f14e45f", "items": [], "updated_at": None}

    payload = {
        "items": [
            {"source_term": "ルフィ", "target_term": "Луффи", "note": "main character"},
            {"source_term": "海賊", "target_term": "пират", "case_sensitive": True},
        ]
    }
    saved = await client.put("/titles/merged:8f14e45f/glossary", json=payload)
    assert saved.status_code == 200
    body = saved.json()
    assert [item["source_term"] for item in body["items"]] == ["ルフィ", "海賊"]
    assert body["updated_at"] is not None

    fetched = await client.get("/titles/merged:8f14e45f/glossary")
    assert fetched.json() == body

    replaced = await client.put(
        "/titles/merged:8f14e45f/glossary",
        json={"items": [{"source_term": "海賊", "target_term": "корсар"}]},
    )
    assert [item["source_term"] for item in replaced.json()["items"]] == ["海賊"]
    assert replaced.json()["items"][0]["target_term"] == "корсар"


async def test_glossary_rejects_duplicates_and_empty_terms(client: Any) -> None:
    """Bad payloads are ``400``/``422``, never a silent primary-key clash."""
    duplicate = {
        "items": [
            {"source_term": "a", "target_term": "b"},
            {"source_term": "a", "target_term": "c"},
        ]
    }
    assert (
        await client.put("/titles/merged:8f14e45f/glossary", json=duplicate)
    ).status_code == 400
    assert (
        await client.put(
            "/titles/merged:8f14e45f/glossary",
            json={"items": [{"source_term": "  ", "target_term": "b"}]},
        )
    ).status_code == 400
    assert (
        await client.put("/titles/merged:8f14e45f/glossary", json={"items": "nope"})
    ).status_code == 422


async def test_glossaries_are_independent_per_title(client: Any) -> None:
    """Two titles keep their own glossary."""
    await client.put(
        "/titles/t1/glossary", json={"items": [{"source_term": "x", "target_term": "икс"}]}
    )
    other = await client.get("/titles/t2/glossary")
    assert other.json()["items"] == []


def test_similar_score_prefers_genre_overlap(app: Any) -> None:
    """The ranking helper is deterministic and explains its order."""
    from app.services.title_view import similar_score

    base = Title(
        id="a:1", primary_source_id="a", native_id="1", title="Base",
        genres=["action", "drama"], content_type="manga", year=2020, rating=8.0,
        fetched_at=utcnow(),
    )
    close = Title(
        id="b:2", primary_source_id="b", native_id="2", title="Close",
        genres=["action", "drama"], content_type="manga", year=2021, rating=8.2,
        fetched_at=base.fetched_at,
    )
    far = Title(
        id="c:3", primary_source_id="c", native_id="3", title="Far",
        genres=["cooking"], content_type="manhwa", year=2005, rating=3.0,
        fetched_at=base.fetched_at,
    )
    assert similar_score(base, close) > similar_score(base, far)
    assert similar_score(base, far) == 0.0
