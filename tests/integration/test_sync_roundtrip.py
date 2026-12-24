"""Synchronization round-trip between two devices (CONTRACTS.md 1.7, 2.6, 8; D-08).

* device A pushes, device B pulls (criterion 10);
* a repeated pull with ``If-None-Match`` answers ``304`` with an empty body
  (invariant 11);
* two devices writing the same ``(kind, key)`` inside the skew window produce
  ``conflict: true`` and no automatic merge; ``POST /sync/resolve`` then applies a
  decision (invariant 12);
* an envelope record carrying a secret-like field is ``422`` (invariant 2) and the
  ``secrets`` table is never serialized by any transport (invariant 1).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from app.db.models_v2 import Secret
from sqlalchemy import select

PROGRESS_KEY = "fakealpha:alpha-1"
DEVICE_A = "device-aaaa"
DEVICE_B = "device-bbbb"


def envelope(records: list[dict[str, Any]], *, device_id: str = DEVICE_A) -> dict[str, Any]:
    """A minimal, valid ``mangaflow.sync`` envelope (section 2.6)."""
    return {
        "format": "mangaflow.sync",
        "version": 1,
        "device_id": device_id,
        "records": records,
    }


def progress_record(
    *, device_id: str, updated_at: str, page: int, progress: float
) -> dict[str, Any]:
    """One ``progress`` record."""
    return {
        "kind": "progress",
        "key": PROGRESS_KEY,
        "updated_at": updated_at,
        "device_id": device_id,
        "deleted": False,
        "conflict": False,
        "data": {
            "chapter_id": "fakealpha:alpha-1-c1",
            "page": page,
            "pages_count": 24,
            "progress": progress,
        },
    }


async def test_push_pull_304_conflict_and_resolve(client: httpx.AsyncClient) -> None:
    """The reference HTTP transport, end to end."""
    pushed = await client.post(
        "/sync/push",
        json=envelope([progress_record(device_id=DEVICE_A, updated_at="2026-01-05T18:20:00.000Z", page=7, progress=0.29)]),
        headers={"X-Device-Id": DEVICE_A},
    )
    assert pushed.status_code == 200, pushed.text
    assert pushed.json()["applied"] == 1
    assert pushed.headers["ETag"]

    state = await client.get("/sync/state", headers={"X-Device-Id": DEVICE_B})
    assert state.status_code == 200, state.text
    assert state.json()["records"] == 1
    assert state.json()["conflicts"] == 0

    pull = await client.get("/sync/pull", headers={"X-Device-Id": DEVICE_B})
    assert pull.status_code == 200, pull.text
    records = pull.json()["records"]
    assert len(records) == 1
    assert records[0]["key"] == PROGRESS_KEY
    assert records[0]["device_id"] == DEVICE_A
    assert records[0]["data"]["page"] == 7
    etag = pull.headers["ETag"]

    not_modified = await client.get("/sync/pull", headers={"If-None-Match": etag})
    assert not_modified.status_code == 304, not_modified.text
    assert not_modified.content == b""

    # Device B writes the same key 1 second later: inside MANGAFLOW_SYNC_SKEW_SECONDS.
    conflicted = await client.post(
        "/sync/push",
        json=envelope(
            [progress_record(device_id=DEVICE_B, updated_at="2026-01-05T18:20:01.000Z", page=9, progress=0.42)],
            device_id=DEVICE_B,
        ),
        headers={"X-Device-Id": DEVICE_B},
    )
    assert conflicted.status_code == 200, conflicted.text
    assert conflicted.json()["conflicts"] == 1
    assert conflicted.json()["applied"] == 0
    assert conflicted.json()["conflict_keys"] == [f"progress:{PROGRESS_KEY}"]

    after_conflict = await client.get("/sync/pull", headers={"X-Device-Id": DEVICE_B})
    flagged = [
        record for record in after_conflict.json()["records"] if record["key"] == PROGRESS_KEY
    ]
    assert flagged and flagged[0]["conflict"] is True
    assert flagged[0]["data"]["page"] == 7  # nothing was merged automatically

    state_conflict = await client.get("/sync/state", headers={"X-Device-Id": DEVICE_B})
    assert state_conflict.json()["conflicts"] == 1

    resolved = await client.post(
        "/sync/resolve",
        json={
            "kind": "progress",
            "key": PROGRESS_KEY,
            "winner_device_id": DEVICE_B,
            "resolution": "manual",
            "performed_by": "integration",
        },
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["ok"] is True
    assert resolved.json()["applied_device_id"] == DEVICE_B

    final = await client.get("/sync/pull", headers={"X-Device-Id": DEVICE_B})
    winner = [item for item in final.json()["records"] if item["key"] == PROGRESS_KEY]
    assert winner and winner[0]["conflict"] is False
    assert winner[0]["data"]["page"] == 9
    assert winner[0]["data"]["progress"] == 0.42

    devices = await client.get("/sync/devices", headers={"X-Device-Id": DEVICE_B})
    assert devices.status_code == 200, devices.text
    assert {item["id"] for item in devices.json()["items"]} == {DEVICE_A, DEVICE_B}


async def test_envelope_with_a_secret_like_field_is_rejected(client: httpx.AsyncClient) -> None:
    """Invariant 2: ``token|secret|password|cookie|key`` inside a record is ``422``."""
    record = progress_record(
        device_id=DEVICE_A, updated_at="2026-01-05T18:20:00.000Z", page=1, progress=0.1
    )
    record["data"]["api_token"] = "leaked"
    response = await client.post("/sync/push", json=envelope([record]))
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "validation_error"
    assert "api_token" in body["detail"]

    # Nothing was stored, so the profile still has zero records.
    state = await client.get("/sync/state")
    assert state.json()["records"] == 0


async def test_exported_envelope_never_contains_the_secrets_table(
    app: Any, client: httpx.AsyncClient, upsert_secret: Any, tmp_path: Path
) -> None:
    """Invariant 1: a row in ``secrets`` never reaches a sync envelope or its file."""
    await client.post(
        "/sync/push",
        json=envelope(
            [
                progress_record(
                    device_id=DEVICE_A, updated_at="2026-01-05T18:20:00.000Z", page=3, progress=0.2
                )
            ]
        ),
    )
    marker = await upsert_secret(app, "PLAINTEXT-SECRET-MARKER")

    exported = await client.post("/sync/export", json={"transport": "folder"})
    assert exported.status_code == 200, exported.text
    location = exported.json()["location"]
    assert location, exported.text

    written = Path(location)
    assert written.is_file(), location
    payload = written.read_bytes()
    assert marker.encode("utf-8") not in payload
    document = json.loads(payload.decode("utf-8"))
    assert document["format"] == "mangaflow.sync"
    assert len(document["records"]) == 1
    serialized = json.dumps(document).casefold()
    for forbidden in ("token", "secret", "password", "cookie"):
        assert forbidden not in serialized

    # The secret is really in the database - the export is what excludes it.
    assert await _secret_keys(app) == ["api_key"]


async def _secret_keys(application: Any) -> list[str]:
    """Primary keys currently stored in ``secrets``."""
    async with application.state.database.session() as session:
        return [str(key) for key in (await session.scalars(select(Secret.key))).all()]


async def test_import_round_trip_between_two_profiles(client: httpx.AsyncClient) -> None:
    """``POST /sync/import`` applies an envelope that another device exported."""
    await client.post(
        "/sync/push",
        json=envelope(
            [
                {
                    "kind": "favorite",
                    "key": "fakealpha:alpha-2",
                    "updated_at": "2026-01-05T18:20:00.000Z",
                    "device_id": DEVICE_A,
                    "deleted": False,
                    "data": {"added": True},
                }
            ]
        ),
    )
    exported = await client.post("/sync/export", json={"transport": "folder"})
    assert exported.status_code == 200, exported.text
    document = json.loads(Path(exported.json()["location"]).read_text("utf-8"))

    other = await client.post(
        "/auth/local", json={"device_id": "second-device", "nickname": "Second"}
    )
    assert other.status_code == 200, other.text
    other_token = other.json()["token"]

    imported = await client.post(
        "/sync/import",
        json={"transport": "folder", "envelope": document},
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["applied"] == 1

    state = await client.get(
        "/sync/state", headers={"Authorization": f"Bearer {other_token}"}
    )
    assert state.json()["records"] == 1
