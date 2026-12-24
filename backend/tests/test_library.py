"""Favorites, history, bookmarks, downloads and the auth flow."""

from __future__ import annotations

from urllib.parse import quote

TITLE_ID = "fake:t1"
CHAPTER_ID = "fake:t1-c1"


async def test_auth_local_and_me(client) -> None:
    """A device id yields a token; the token identifies the profile."""
    response = await client.post(
        "/auth/local", json={"device_id": "device-1", "nickname": "Reader"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["token"]
    assert body["profile"]["id"].startswith("u_")
    assert body["profile"]["nickname"] == "Reader"
    assert body["profile"]["created_at"].endswith("Z")

    me = await client.get(
        "/auth/me", headers={"Authorization": f"Bearer {body['token']}"}
    )
    assert me.status_code == 200
    assert me.json()["id"] == body["profile"]["id"]

    repeat = await client.post("/auth/local", json={"device_id": "device-1"})
    assert repeat.json()["profile"]["id"] == body["profile"]["id"]


async def test_auth_me_and_invalid_token(client) -> None:
    """Missing or forged tokens are rejected with ``401``."""
    assert (await client.get("/auth/me")).status_code == 401
    forged = await client.get(
        "/auth/me", headers={"Authorization": "Bearer not.a.token"}
    )
    assert forged.status_code == 401


async def test_favorites_roundtrip(client) -> None:
    """Add, list and remove a favorite (URL-encoded global id)."""
    added = await client.post("/library/favorites", json={"title_id": TITLE_ID})
    assert added.status_code == 200
    assert added.json() == {"ok": True, "is_favorite": True}

    listing = await client.get("/library/favorites")
    body = listing.json()
    assert body["total"] == 1
    card = body["items"][0]
    assert card["id"] == TITLE_ID
    assert card["is_favorite"] is True
    assert card["title"] == "Alpha"

    again = await client.post("/library/favorites", json={"title_id": TITLE_ID})
    assert again.json()["is_favorite"] is True
    assert (await client.get("/library/favorites")).json()["total"] == 1

    removed = await client.delete(f"/library/favorites/{quote(TITLE_ID, safe='')}")
    assert removed.json() == {"ok": True, "is_favorite": False}
    assert (await client.get("/library/favorites")).json()["total"] == 0


async def test_history_progress_and_clear(client) -> None:
    """Progress lands in history with the computed fraction."""
    saved = await client.post(
        "/library/progress",
        json={"title_id": TITLE_ID, "chapter_id": CHAPTER_ID, "page": 6, "pages_count": 24},
    )
    assert saved.json() == {"ok": True}

    body = (await client.get("/library/history")).json()
    assert body["total"] == 1
    entry = body["items"][0]
    assert entry["title_id"] == TITLE_ID
    assert entry["chapter_id"] == CHAPTER_ID
    assert entry["page"] == 6
    assert entry["pages_count"] == 24
    assert entry["progress"] == 0.25
    assert entry["title_name"] == "Alpha"
    assert entry["updated_at"].endswith("Z")

    deleted = await client.delete(f"/library/history/{quote(TITLE_ID, safe='')}")
    assert deleted.json() == {"ok": True}
    assert (await client.get("/library/history")).json()["total"] == 0

    await client.post(
        "/library/progress",
        json={"title_id": TITLE_ID, "chapter_id": CHAPTER_ID, "page": 1},
    )
    cleared = await client.delete("/library/history")
    assert cleared.json()["cleared"] == 1


async def test_bookmarks_roundtrip(client) -> None:
    """Bookmarks store a chapter snapshot and expose the ``Chapter`` shape."""
    added = await client.post("/library/bookmarks", json={"chapter_id": CHAPTER_ID})
    assert added.json() == {"ok": True, "is_bookmarked": True}

    items = (await client.get("/library/bookmarks")).json()["items"]
    assert len(items) == 1
    chapter = items[0]
    assert chapter["id"] == CHAPTER_ID
    assert chapter["title_id"] == TITLE_ID
    assert chapter["is_bookmarked"] is True
    assert chapter["number"] == 1.0
    assert chapter["pages_count"] == 2

    removed = await client.delete(f"/library/bookmarks/{quote(CHAPTER_ID, safe='')}")
    assert removed.json() == {"ok": True, "is_bookmarked": False}
    assert (await client.get("/library/bookmarks")).json()["items"] == []


async def test_downloads_roundtrip(client) -> None:
    """Downloads store the client-reported offline manifest."""
    added = await client.post(
        "/library/downloads",
        json={
            "chapter_id": CHAPTER_ID,
            "title_id": TITLE_ID,
            "title_name": "Alpha",
            "chapter_number": 1.0,
            "pages_count": 2,
        },
    )
    assert added.json() == {"ok": True}

    items = (await client.get("/library/downloads")).json()["items"]
    assert len(items) == 1
    assert items[0]["chapter_id"] == CHAPTER_ID
    assert items[0]["cached_at"].endswith("Z")

    removed = await client.delete(f"/library/downloads/{quote(CHAPTER_ID, safe='')}")
    assert removed.json() == {"ok": True}
    assert (await client.get("/library/downloads")).json()["items"] == []


async def test_chapter_flags_reflect_library_state(client) -> None:
    """Chapter responses carry bookmark/download/read flags and progress."""
    await client.post("/library/bookmarks", json={"chapter_id": CHAPTER_ID})
    await client.post(
        "/library/downloads", json={"chapter_id": CHAPTER_ID, "pages_count": 2}
    )
    await client.post(
        "/library/progress",
        json={"title_id": TITLE_ID, "chapter_id": CHAPTER_ID, "page": 1, "pages_count": 2},
    )
    chapter = (await client.get(f"/chapters/{quote(CHAPTER_ID, safe='')}")).json()
    assert chapter["is_bookmarked"] is True
    assert chapter["is_downloaded"] is True
    assert chapter["read"] is True
    assert chapter["progress"] == 0.5


async def test_home_feed_shape(client) -> None:
    """``/home`` returns four sections and never null."""
    await client.post(
        "/library/progress",
        json={"title_id": TITLE_ID, "chapter_id": CHAPTER_ID, "page": 2, "pages_count": 4},
    )
    body = (await client.get("/home")).json()
    assert set(body) == {"continue_reading", "latest", "popular", "genres"}
    assert isinstance(body["continue_reading"], list)
    assert body["continue_reading"][0]["title_id"] == TITLE_ID
    assert isinstance(body["latest"], list) and isinstance(body["popular"], list)
    assert body["genres"] and body["genres"][0]["name_ru"]


async def test_settings_mirror(client) -> None:
    """Settings round-trip with partial updates."""
    initial = (await client.get("/settings")).json()
    assert initial == {
        "translation_target_lang": "ru",
        "auto_translate": True,
        "image_quality": "high",
        "theme": "dark",
        "reader_mode": "auto",
    }
    updated = (
        await client.put("/settings", json={"theme": "light", "reader_mode": "paged"})
    ).json()
    assert updated["theme"] == "light"
    assert updated["reader_mode"] == "paged"
    assert updated["translation_target_lang"] == "ru"
    assert (await client.get("/settings")).json() == updated
    assert (await client.put("/settings", json={"theme": "neon"})).status_code == 422
