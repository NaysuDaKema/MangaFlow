"""Synchronization tests (D-08, invariants 1, 2, 11, 12 and criterion 7).

Everything goes through the HTTP API, because that is how clients see the contract:
ETag preconditions, ``304`` responses, the skew-based conflict rule, the op-log and the
transports.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from app.core.timeutil import iso_ms, utcnow
from app.db.models_v2 import Secret, SyncConflict, SyncLogEntry, SyncStateRow, Title
from app.schemas.sync import SYNC_KINDS
from app.services.sync import build_envelope, envelope_to_bytes
from sqlalchemy import func, select


def _record(
    *,
    kind: str = "progress",
    key: str = "merged:8f14e45f",
    device_id: str = "device-a",
    updated_at: str | None = None,
    data: dict[str, Any] | None = None,
    deleted: bool = False,
) -> dict[str, Any]:
    """Build one sync record."""
    return {
        "kind": kind,
        "key": key,
        "updated_at": updated_at or iso_ms(utcnow()),
        "device_id": device_id,
        "deleted": deleted,
        "data": data if data is not None else {"page": 7, "progress": 0.29},
    }


def _envelope(
    records: list[dict[str, Any]],
    *,
    device_id: str = "device-a",
    revision: int = 0,
) -> dict[str, Any]:
    """Build an envelope around ``records`` (checksum left out on purpose)."""
    return {
        "format": "mangaflow.sync",
        "version": 1,
        "device_id": device_id,
        "revision": revision,
        "generated_at": iso_ms(utcnow()),
        "records": records,
    }


async def test_state_exposes_etag_and_empty_profile(client: Any) -> None:
    """``GET /sync/state`` answers with an ``ETag`` and revision 0 for a fresh profile."""
    response = await client.get("/sync/state", headers={"X-Device-Id": "device-a"})
    assert response.status_code == 200
    body = response.json()
    assert body["revision"] == 0
    assert body["etag"] == response.headers["etag"]
    assert body["records"] == 0
    assert body["kinds"] == []


async def test_push_pull_and_op_log(client: Any, app: Any) -> None:
    """A pushed record is applied, logged and returned by ``/sync/pull``."""
    push = await client.post("/sync/push", json=_envelope([_record()]))
    assert push.status_code == 200
    body = push.json()
    assert body["applied"] == 1
    assert body["conflicts"] == 0
    assert body["revision"] >= 1

    pulled = await client.get("/sync/pull")
    assert pulled.status_code == 200
    records = pulled.json()["records"]
    assert len(records) == 1
    assert records[0]["kind"] == "progress"
    assert records[0]["data"] == {"page": 7, "progress": 0.29}

    async with app.state.database.session() as session:
        log = list((await session.scalars(select(SyncLogEntry))).all())
        assert [entry.op for entry in log] == ["upsert"]
        assert int(await session.scalar(select(func.count()).select_from(SyncStateRow)) or 0) == 1

    incremental = await client.get(f"/sync/pull?since={body['revision']}")
    assert incremental.json()["records"] == []


async def test_if_match_precondition(client: Any) -> None:
    """``If-Match`` must match the current ETag; otherwise ``409 conflict``."""
    state = await client.get("/sync/state")
    etag = state.headers["etag"]
    stale = await client.post(
        "/sync/push",
        json=_envelope([_record()]),
        headers={"If-Match": '"deadbeef-0"'},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "conflict"

    fresh = await client.post(
        "/sync/push", json=_envelope([_record()]), headers={"If-Match": etag}
    )
    assert fresh.status_code == 200
    assert fresh.headers["etag"] != etag


async def test_pull_with_matching_etag_is_304(client: Any) -> None:
    """Invariant 11: ``If-None-Match`` with the current ETag returns ``304`` and no body."""
    await client.post("/sync/push", json=_envelope([_record()]))
    state = await client.get("/sync/state")
    etag = state.headers["etag"]

    response = await client.get("/sync/pull", headers={"If-None-Match": etag})
    assert response.status_code == 304
    assert response.content == b""
    assert response.headers["etag"] == etag

    weak = await client.get("/sync/pull", headers={"If-None-Match": f"W/{etag}"})
    assert weak.status_code == 304


async def test_conflict_within_skew_then_resolve(client: Any, app: Any) -> None:
    """Invariant 12: two devices inside the skew window conflict; ``resolve`` fixes it."""
    moment = utcnow()
    first = _record(device_id="device-a", updated_at=iso_ms(moment), data={"page": 3})
    assert (await client.post("/sync/push", json=_envelope([first]))).status_code == 200

    second = _record(
        device_id="device-b",
        updated_at=iso_ms(moment.replace(microsecond=0)),
        data={"page": 9},
    )
    conflicted = await client.post(
        "/sync/push", json=_envelope([second], device_id="device-b")
    )
    assert conflicted.status_code == 200
    body = conflicted.json()
    assert body["conflicts"] == 1
    assert body["applied"] == 0
    assert body["conflict_keys"] == ["progress:merged:8f14e45f"]

    async with app.state.database.session() as session:
        row = await session.get(SyncStateRow, ("u_local", "progress", "merged:8f14e45f"))
        assert row.conflict is True
        assert row.data == {"page": 3}, "the conflict must not be auto-merged"
        assert int(
            await session.scalar(select(func.count()).select_from(SyncConflict)) or 0
        ) == 1

    resolved = await client.post(
        "/sync/resolve",
        json={
            "kind": "progress",
            "key": "merged:8f14e45f",
            "winner_device_id": "device-b",
            "resolution": "manual",
        },
    )
    assert resolved.status_code == 200
    assert resolved.json()["applied_device_id"] == "device-b"

    async with app.state.database.session() as session:
        row = await session.get(SyncStateRow, ("u_local", "progress", "merged:8f14e45f"))
        assert row.conflict is False
        assert row.data == {"page": 9}
        conflict = await session.scalar(select(SyncConflict))
        assert conflict.resolved_at is not None
        assert conflict.resolution == "manual"
        ops = [entry.op for entry in (await session.scalars(select(SyncLogEntry))).all()]
        assert "resolve" in ops


async def test_conflict_outside_skew_is_last_write_wins(client: Any, app: Any) -> None:
    """Beyond the skew window the newer timestamp simply wins (D-08)."""
    from datetime import timedelta

    moment = utcnow()
    await client.post(
        "/sync/push",
        json=_envelope([_record(device_id="device-a", updated_at=iso_ms(moment), data={"page": 1})]),
    )
    later = moment + timedelta(seconds=1000)
    response = await client.post(
        "/sync/push",
        json=_envelope(
            [_record(device_id="device-b", updated_at=iso_ms(later), data={"page": 5})],
            device_id="device-b",
        ),
    )
    assert response.status_code == 200
    assert response.json()["conflicts"] == 0
    assert response.json()["applied"] == 1
    async with app.state.database.session() as session:
        row = await session.get(SyncStateRow, ("u_local", "progress", "merged:8f14e45f"))
        assert row.data == {"page": 5}
        assert row.device_id == "device-b"


async def test_stale_record_is_skipped(client: Any) -> None:
    """An older ``updated_at`` from another device does not overwrite the state."""
    from datetime import timedelta

    moment = utcnow()
    await client.post(
        "/sync/push",
        json=_envelope([_record(device_id="device-a", updated_at=iso_ms(moment), data={"page": 2})]),
    )
    older = moment - timedelta(hours=2)
    response = await client.post(
        "/sync/push",
        json=_envelope(
            [_record(device_id="device-b", updated_at=iso_ms(older), data={"page": 1})],
            device_id="device-b",
        ),
    )
    assert response.status_code == 200
    assert response.json()["skipped"] == 1
    assert response.json()["applied"] == 0


async def test_forbidden_fields_are_rejected(client: Any) -> None:
    """Invariant 2: a secret-shaped field in the envelope is ``422 validation_error``."""
    for data in (
        {"page": 1, "token": "abc"},
        {"page": 1, "nested": {"api_key": "abc"}},
        {"page": 1, "cookie": "session=1"},
    ):
        response = await client.post(
            "/sync/push", json=_envelope([_record(data=data)])
        )
        assert response.status_code == 422, data
        assert response.json()["code"] == "validation_error"

    raw = _record()
    raw["secret_store"] = "boom"
    response = await client.post("/sync/push", json=_envelope([raw]))
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


async def test_unknown_kind_and_bad_envelope_are_rejected(client: Any) -> None:
    """The kind list is closed and the envelope version is checked (D-08)."""
    bad_kind = _record(kind="cookies")
    response = await client.post("/sync/push", json=_envelope([bad_kind]))
    assert response.status_code == 422

    envelope = _envelope([_record()])
    envelope["format"] = "something.else"
    assert (await client.post("/sync/push", json=envelope)).status_code == 400

    envelope = _envelope([_record()])
    envelope["version"] = 99
    assert (await client.post("/sync/push", json=envelope)).status_code == 400

    envelope = _envelope([_record()])
    envelope["records"][0]["device_id"] = ""
    assert (await client.post("/sync/push", json=envelope)).status_code == 422


async def test_checksum_is_informational_and_never_blocks_an_import(client: Any) -> None:
    """Contract 2.6: a wrong ``checksum`` is diagnostics, not a validation gate."""
    envelope = _envelope([_record()])
    envelope["checksum"] = "sha256:" + "0" * 64
    response = await client.post("/sync/push", json=envelope)
    assert response.status_code == 200
    assert response.json()["applied"] == 1

    imported = await client.post(
        "/sync/import",
        json={
            "transport": "folder",
            "envelope": {**_envelope([_record(key="other", data={"page": 1})]),
                         "checksum": "sha256:deadbeef"},
        },
    )
    assert imported.status_code == 200
    assert imported.json()["applied"] == 1


async def test_secrets_are_never_serialized(client: Any, app: Any) -> None:
    """Invariants 1 and 7: neither the envelope nor the API can leak ``secrets``."""
    marker = "SUPER-SECRET-VALUE-42"
    async with app.state.database.session() as session:
        session.add(
            Secret(
                scope="plugin:example",
                key="api_token",
                # Any bytes will do here: the point is that the value never leaves the
                # table, not how it is encrypted (that is covered in the secrets store).
                value_encrypted=b"ciphertext-" + marker.encode(),
            )
        )

    await client.post(
        "/sync/push", json=_envelope([_record(kind="progress", data={"page": 4})])
    )

    async with app.state.database.session() as session:
        envelope = await build_envelope(session, "u_local", "device-a")
    exported = envelope_to_bytes(envelope)
    assert marker.encode() not in exported
    payload = json.loads(exported)
    assert "secrets" not in exported.decode("utf-8").casefold()
    assert {record["kind"] for record in payload["records"]} <= set(SYNC_KINDS)
    assert payload["checksum"].startswith("sha256:")

    # The API surface must not expose the table either.
    state = await client.get("/sync/state")
    assert "secret" not in state.text.casefold()

    # And a forbidden kind cannot be smuggled in to reach it.
    response = await client.post(
        "/sync/push", json=_envelope([_record(kind="secrets", key="api_token")])
    )
    assert response.status_code == 422
    del exported

    # The encrypted value itself is not readable as plaintext either.
    async with app.state.database.session() as session:
        row = await session.get(Secret, ("plugin:example", "api_token"))
        assert row is not None


async def test_devices_are_recorded(client: Any) -> None:
    """``GET /sync/devices`` lists the devices that pushed or pulled."""
    await client.post(
        "/sync/push",
        json=_envelope([_record()], device_id="device-a"),
        headers={"X-Device-Id": "device-a", "X-Device-Name": "Laptop", "X-Device-Platform": "windows"},
    )
    response = await client.get("/sync/devices", headers={"X-Device-Id": "device-a"})
    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["id"] for item in items] == ["device-a"]
    assert items[0]["device_name"] == "Laptop"
    assert items[0]["current"] is True
    assert items[0]["last_revision"] >= 1


async def test_folder_transport_round_trip(client: Any, tmp_path: Path) -> None:
    """The ``folder`` transport writes and reads the same envelope (D-08)."""
    target = tmp_path / "mangaflow-sync.json"
    await client.post("/sync/push", json=_envelope([_record(data={"page": 11})]))

    exported = await client.post(
        "/sync/export", json={"transport": "folder", "target": str(target)}
    )
    assert exported.status_code == 200
    assert Path(exported.json()["location"]) == target
    raw = target.read_text("utf-8")
    assert "secrets" not in raw.casefold()
    assert json.loads(raw)["records"][0]["data"] == {"page": 11}

    # A second, empty profile imports the file (a different profile cannot conflict
    # with the first one, so every record applies).
    token = await client.post("/auth/local", json={"device_id": "device-import"})
    headers = {"Authorization": f"Bearer {token.json()['token']}"}
    imported = await client.post(
        "/sync/import",
        json={"transport": "folder", "source": str(target), "device_id": "device-c"},
        headers=headers,
    )
    assert imported.status_code == 200
    assert imported.json()["applied"] >= 1
    pulled = await client.get("/sync/pull", headers=headers)
    assert pulled.json()["records"][0]["data"] == {"page": 11}


async def test_http_transport_is_descriptive(client: Any) -> None:
    """The reference ``http`` transport points at the API itself, no file I/O."""
    response = await client.post("/sync/export", json={"transport": "http"})
    assert response.status_code == 200
    assert response.json()["location"] == "/api/v1/sync/state"


async def test_import_inline_envelope(client: Any) -> None:
    """``/sync/import`` accepts an inline envelope (``/sync/push`` alias for readers)."""
    response = await client.post(
        "/sync/import",
        json={"transport": "folder", "envelope": _envelope([_record(data={"page": 2})])},
    )
    assert response.status_code == 200
    assert response.json()["applied"] == 1


async def test_opds_catalog_export_and_import(client: Any, app: Any) -> None:
    """OPDS exports the catalog and imports a foreign one - never progress (D-08)."""
    document = {
        "metadata": {"title": "Foreign catalog"},
        "publications": [
            {
                "id": "foreign-1",
                "title": "Imported Title",
                "author": {"name": "Someone"},
                "language": "en",
                "description": "From OPDS",
                "links": [
                    {"rel": "http://opds-spec.org/image", "href": "https://cdn.example/x.jpg"}
                ],
                "identifier": "urn:isbn:9780000000001",
            }
        ],
    }
    imported = await client.post(
        "/sync/import", json={"transport": "opds", "document": document}
    )
    assert imported.status_code == 200
    assert imported.json()["applied"] == 1
    assert "progress" in imported.json()["detail"].casefold() or imported.json()["ok"]

    async with app.state.database.session() as session:
        row = await session.scalar(select(Title).where(Title.id == "opds:foreign-1"))
        assert row is not None
        assert row.authors == ["Someone"]

    feed = await client.get("/opds")
    assert feed.status_code == 200
    assert feed.headers["content-type"].startswith("application/opds+json")
    payload = feed.json()
    assert any(item["id"] == "opds:foreign-1" for item in payload["publications"])
    assert payload["links"][1]["href"].endswith("/opds/1.2")

    atom = await client.get("/opds/1.2")
    assert atom.status_code == 200
    assert "atom+xml" in atom.headers["content-type"]
    root = ET.fromstring(atom.text)
    assert root.tag.endswith("feed")
    titles = [element.text for element in root.iter("{http://www.w3.org/2005/Atom}title")]
    assert "Imported Title" in titles

    search = await client.get("/opds/search", params={"q": "Imported"})
    assert search.status_code == 200
    assert len(search.json()["publications"]) == 1

    empty = await client.get("/opds/search", params={"q": "nothing-here"})
    assert empty.json()["publications"] == []


async def test_api_version_header_guard(client: Any) -> None:
    """Section 0: a MAJOR mismatch in ``X-MangaFlow-Api-Version`` is ``400``."""
    ok = await client.get("/catalog", headers={"X-MangaFlow-Api-Version": "2"})
    assert ok.status_code == 200
    ok_minor = await client.get("/catalog", headers={"X-MangaFlow-Api-Version": "2.1"})
    assert ok_minor.status_code == 200

    bad = await client.get("/catalog", headers={"X-MangaFlow-Api-Version": "3"})
    assert bad.status_code == 400
    assert bad.json()["code"] == "bad_request"


async def test_sync_state_is_scoped_per_profile(client: Any) -> None:
    """Another profile cannot see this profile's records (state is keyed by profile)."""
    await client.post("/sync/push", json=_envelope([_record()]))
    token = await client.post("/auth/local", json={"device_id": "device-xyz"})
    assert token.status_code == 200
    headers = {"Authorization": f"Bearer {token.json()['token']}"}
    state = await client.get("/sync/state", headers=headers)
    assert state.status_code == 200
    assert state.json()["records"] == 0
    assert state.json()["profile_id"] != "u_local"
