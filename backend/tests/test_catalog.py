"""Catalog filters, sorting and pagination against the fake source."""

from __future__ import annotations


async def test_catalog_default_listing(client) -> None:
    """The card shape matches the contract."""
    response = await client.get("/catalog", params={"source": "fake"})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert body["page"] == 1
    assert body["page_size"] == 24
    assert body["has_more"] is False
    card = body["items"][0]
    assert card["id"].startswith("fake:")
    assert card["source_id"] == "fake"
    assert card["source_name"] == "Fake source"
    assert card["type"] in {"manga", "manhwa", "manhua"}
    assert card["status"] in {"ongoing", "completed", "hiatus", "dropped", "unknown"}
    assert card["cover_proxy_url"].startswith("/api/v1/image?url=")
    assert card["translation_status"] == "none"
    assert card["is_favorite"] is False
    assert isinstance(card["alt_titles"], list)
    assert card["updated_at"].endswith("Z")


async def test_catalog_search_filter(client) -> None:
    """``q`` filters by title."""
    body = (await client.get("/catalog", params={"source": "fake", "q": "alp"})).json()
    assert [item["title"] for item in body["items"]] == ["Alpha"]
    assert body["total"] == 1


async def test_catalog_genre_filter_is_and_semantics(client) -> None:
    """``genres`` requires every genre (AND)."""
    body = (
        await client.get("/catalog", params={"source": "fake", "genres": "action,drama"})
    ).json()
    assert [item["title"] for item in body["items"]] == ["Alpha"]
    only_action = (
        await client.get("/catalog", params={"source": "fake", "genres": "action"})
    ).json()
    assert {item["title"] for item in only_action["items"]} == {"Alpha", "Gamma"}


async def test_catalog_enums_and_ranges(client) -> None:
    """Type, status, year and language filters map to the contract enums."""
    manhwa = (
        await client.get("/catalog", params={"source": "fake", "type": "manhwa"})
    ).json()
    assert [item["title"] for item in manhwa["items"]] == ["Beta"]
    assert manhwa["items"][0]["type"] == "manhwa"
    completed = (
        await client.get("/catalog", params={"source": "fake", "status": "completed"})
    ).json()
    assert [item["title"] for item in completed["items"]] == ["Beta"]
    recent = (
        await client.get("/catalog", params={"source": "fake", "year_from": 2020})
    ).json()
    assert {item["title"] for item in recent["items"]} == {"Alpha", "Gamma"}
    korean = (
        await client.get("/catalog", params={"source": "fake", "original_language": "ko"})
    ).json()
    assert [item["title"] for item in korean["items"]] == ["Beta"]


async def test_catalog_sorting(client) -> None:
    """Every documented sort key orders the merged result locally."""
    by_title = (
        await client.get("/catalog", params={"source": "fake", "sort": "title"})
    ).json()
    assert [item["title"] for item in by_title["items"]] == ["Alpha", "Beta", "Gamma"]
    by_rating = (
        await client.get("/catalog", params={"source": "fake", "sort": "rating"})
    ).json()
    assert [item["title"] for item in by_rating["items"]] == ["Gamma", "Alpha", "Beta"]
    by_chapters = (
        await client.get("/catalog", params={"source": "fake", "sort": "chapters"})
    ).json()
    assert by_chapters["items"][0]["title"] == "Alpha"
    assert by_chapters["items"][0]["chapters_count"] == 3


async def test_catalog_pagination(client) -> None:
    """1-based pagination with ``has_more``."""
    first = (
        await client.get("/catalog", params={"source": "fake", "page_size": 2, "page": 1})
    ).json()
    assert len(first["items"]) == 2
    assert first["total"] == 3
    assert first["has_more"] is True
    second = (
        await client.get("/catalog", params={"source": "fake", "page_size": 2, "page": 2})
    ).json()
    assert len(second["items"]) == 1
    assert second["has_more"] is False


async def test_catalog_rejects_bad_filters(client) -> None:
    """Malformed filters are ``400``; unknown sources are ``404``."""
    assert (await client.get("/catalog", params={"sort": "nope"})).status_code == 400
    assert (await client.get("/catalog", params={"type": "novel"})).status_code == 400
    assert (await client.get("/catalog", params={"status": "wip"})).status_code == 400
    assert (
        await client.get("/catalog", params={"year_from": 2020, "year_to": 2010})
    ).status_code == 400
    assert (await client.get("/catalog", params={"source": "ghost"})).status_code == 404


async def test_catalog_disabled_source_is_conflict(client) -> None:
    """A disabled source answers ``409`` (contract error table)."""
    response = await client.post("/sources/fake/enable", json={"enabled": False})
    assert response.json()["enabled"] is False
    conflict = await client.get("/catalog", params={"source": "fake"})
    assert conflict.status_code == 409
    assert "disabled" in conflict.json()["detail"].lower()


async def test_genres_dictionary(client) -> None:
    """``GET /genres`` serves the shipped dictionary."""
    body = (await client.get("/genres")).json()
    assert body["items"]
    first = body["items"][0]
    assert set(first) == {"id", "name", "name_ru"}
    assert any(
        item["id"] == "action" and item["name_ru"] == "Экшен" for item in body["items"]
    )
