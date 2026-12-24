"""Acceptance checks for the findings that QA reported and the product agents closed.

The module started as ``test_runtime_gap_evidence.py``, a *characterisation* collector: it
recorded that repeated crawls re-journalled merges (F-1) and that a plugin installed through
the API was never wired into the source registry (F-2). Both findings are now closed, so the
collector was turned into a **verification** suite that asserts the correct behaviour and
records the observed numbers into ``tests/integration/evidence/findings_verification.json``.

Covered here:

* F-1 - repeated crawls no longer add ``title_merges`` journals and the canonical owner of a
  merged family is stable (criterion 9);
* F-2 - ``install`` + ``enable`` make the plugin a source of the running backend, so
  ``GET /catalog?source=<plugin>`` answers ``200`` with a non-empty list **without** a manual
  ``register_into`` call, and the same holds after an application restart on the same database
  (criteria 2 and 11).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.db.models_v2 import KnownChapter, KnownTitle, Title, TitleMerge
from app.services.title_view import resolve_canonical
from fakes import (
    abi_module,
    install_fake_sources,
    manifest_dict,
    plugin_upload,
    run_refresh,
    search_response,
    table_count,
)
from sqlalchemy import select

EVIDENCE_PATH = Path(__file__).resolve().parent / "evidence" / "findings_verification.json"
PROBE_PLUGIN = "probe_evidence"
#: One title the fixture WASM plugin returns (see ``fakes.search_response``).
PROBE_TITLE = {
    "id": "probe-1",
    "title": "Probe",
    "external_ids": {"mal": "99001"},
    "type": "manga",
}


async def _canonical(application: Any, title_id: str) -> str:
    async with application.state.database.session() as session:
        return await resolve_canonical(session, title_id)


async def _journals(application: Any) -> list[dict[str, Any]]:
    async with application.state.database.session() as session:
        rows = list(
            (
                await session.scalars(select(TitleMerge).order_by(TitleMerge.created_at.asc()))
            ).all()
        )
    return [
        {
            "id": row.id,
            "method": row.method,
            "canonical_title_id": row.canonical_title_id,
            "merged_title_ids": list(row.merged_title_ids or []),
            "performed_by": row.performed_by,
            "reverted": row.reverted_at is not None,
        }
        for row in rows
    ]


async def test_repeated_crawl_is_idempotent_for_merges_and_known_rows(
    make_app: Any, page_server: Any, open_client: Any
) -> None:
    """F-1 closed: three crawl passes keep one merge journal and one canonical owner."""
    application = await make_app(MANGAFLOW_UPDATE_ENABLED="true")
    install_fake_sources(application, page_server, catalog=False, shared_crawl=True)
    client = await open_client(application)

    passes: list[dict[str, Any]] = []
    for index in range(3):
        job = await run_refresh(client)
        assert job["status"] == "completed", job
        passes.append(
            {
                "pass": index + 1,
                "new_titles": job["new_titles"],
                "known_titles": await table_count(application, KnownTitle),
                "known_chapters": await table_count(application, KnownChapter),
                "titles": await table_count(application, Title),
                "title_merges": await table_count(application, TitleMerge),
                "canonical_of_fakebeta_beta_1": await _canonical(application, "fakebeta:beta-1"),
                "canonical_of_fakegamma_gamma_1": await _canonical(application, "fakegamma:gamma-1"),
            }
        )

    # Invariant 8: nothing new is created by a repeat pass.
    assert [entry["known_titles"] for entry in passes] == [3, 3, 3], passes
    assert [entry["known_chapters"] for entry in passes] == [0, 0, 0], passes
    assert [entry["titles"] for entry in passes] == [3, 3, 3], passes
    # F-1: exactly one merge journal, created by the first pass and never repeated.
    assert [entry["title_merges"] for entry in passes] == [1, 1, 1], passes
    # ... and the canonical owner of the family does not flip between passes.
    assert [entry["canonical_of_fakebeta_beta_1"] for entry in passes] == [
        "fakebeta:beta-1"
    ] * 3, passes
    assert [entry["canonical_of_fakegamma_gamma_1"] for entry in passes] == [
        "fakebeta:beta-1"
    ] * 3, passes

    journals = await _journals(application)
    assert len(journals) == 1, journals
    assert journals[0]["method"] == "external_id", journals
    assert journals[0]["merged_title_ids"] == ["fakegamma:gamma-1"], journals
    assert journals[0]["reverted"] is False, journals

    _write_evidence("F1_repeated_crawl_idempotent", {"passes": passes, "journals": journals})


async def test_plugin_enable_makes_it_searchable_and_a_restart_keeps_it(
    app: Any, make_app: Any, client: httpx.AsyncClient, open_client: Any
) -> None:
    """F-2 closed: ``enable`` wires the plugin as a source; a restart keeps it (criterion 2)."""
    module = abi_module(search_response([PROBE_TITLE]))
    manifest = manifest_dict(module, plugin_id=PROBE_PLUGIN)

    registry_ids_before = sorted(app.state.registry.ids())
    assert PROBE_PLUGIN not in registry_ids_before, registry_ids_before

    installed = await client.post("/plugins/install", files=plugin_upload(module, manifest))
    assert installed.status_code == 201, installed.text
    # Installing alone must not publish the plugin as a source.
    assert PROBE_PLUGIN not in app.state.registry.ids()

    enabled = await client.post(f"/plugins/{PROBE_PLUGIN}/enable")
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True
    # The fix: enabling registers the loaded adapter into the source registry.
    assert PROBE_PLUGIN in app.state.registry.ids()

    reloaded = await client.post("/plugins/reload")
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["items"] == [PROBE_PLUGIN]
    assert PROBE_PLUGIN in app.state.registry.ids()

    sources = await client.get("/sources")
    assert sources.status_code == 200, sources.text
    assert PROBE_PLUGIN in {item["id"] for item in sources.json()["items"]}

    first_catalog = await client.get("/catalog", params={"source": PROBE_PLUGIN})
    assert first_catalog.status_code == 200, first_catalog.text
    first_items = first_catalog.json()["items"]
    assert [item["id"] for item in first_items] == [f"{PROBE_PLUGIN}:probe-1"]

    # ---- restart with the same database and the same plugin directory -------------
    settings = app.state.settings
    restarted = await make_app(
        MANGAFLOW_DATABASE_URL=settings.database_url,
        MANGAFLOW_PLUGINS_DIR=str(settings.plugins_path),
    )
    restarted_client = await open_client(restarted)
    assert PROBE_PLUGIN in restarted.state.registry.ids(), sorted(
        restarted.state.registry.ids()
    )

    after_restart = await restarted_client.get("/catalog", params={"source": PROBE_PLUGIN})
    assert after_restart.status_code == 200, after_restart.text
    restart_items = after_restart.json()["items"]
    assert [item["id"] for item in restart_items] == [f"{PROBE_PLUGIN}:probe-1"]

    stored = [
        record.id for record in await app.state.plugin_manager.list_records()
    ]
    assert stored == [PROBE_PLUGIN], stored

    _write_evidence(
        "F2_plugin_enable_and_restart",
        {
            "registry_ids_before_install": registry_ids_before,
            "registry_ids_after_enable": sorted(app.state.registry.ids()),
            "sources_endpoint_ids": sorted(item["id"] for item in sources.json()["items"]),
            "catalog_before_restart": first_catalog.json(),
            "registry_ids_after_restart": sorted(restarted.state.registry.ids()),
            "catalog_after_restart": after_restart.json(),
            "database_url": settings.database_url,
            "plugins_dir": str(settings.plugins_path),
        },
    )


def _write_evidence(key: str, payload: Any) -> None:
    """Merge one observation into the findings evidence file."""
    document: dict[str, Any] = {}
    if EVIDENCE_PATH.is_file():
        document = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    document[key] = payload
    document["collected_by"] = "tests/integration/test_findings_verification.py"
    EVIDENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_PATH.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


@pytest.mark.xfail(
    strict=False,
    reason=(
        "F-8 (open): the plugin audit INSERT contends with the request session's write "
        "transaction on SQLite, so the first plugin-backed /catalog call blocks for the 30 s "
        "connect timeout and the audit entry is lost. The assertion states the required "
        "behaviour; see docs/QA_REPORT.md F-8"
    ),
)
async def test_plugin_audit_entry_survives_the_first_catalog_call(
    app: Any, client: httpx.AsyncClient
) -> None:
    """F-8 (open): a plugin call must be audited and must not wait for a write lock.

    ``CONTRACTS.md`` §5 defines ``plugin_audit`` as the journal of calls/successes and §1.8
    serves it through ``GET /plugins/{id}/audit``; ``ORCHESTRATION.md`` §4 (criterion 11)
    expects plugin calls to be observable.  Measured on the current revision: the first
    plugin-backed ``/catalog`` in a fresh profile took ~32.8 s and the ``search`` entry was
    never written; with the profile already created the same call takes ~11-22 ms.
    """
    module = abi_module(search_response([PROBE_TITLE]))
    manifest = manifest_dict(module, plugin_id=f"{PROBE_PLUGIN}_audit")
    installed = await client.post("/plugins/install", files=plugin_upload(module, manifest))
    assert installed.status_code == 201, installed.text
    enabled = await client.post(f"/plugins/{PROBE_PLUGIN}_audit/enable")
    assert enabled.status_code == 200, enabled.text

    started = time.perf_counter()
    catalog = await client.get("/catalog", params={"source": f"{PROBE_PLUGIN}_audit"})
    first_call_ms = round((time.perf_counter() - started) * 1000, 1)
    audit = await client.get(f"/plugins/{PROBE_PLUGIN}_audit/audit")
    methods_after_first = [entry["method"] for entry in audit.json()["items"]]

    started = time.perf_counter()
    repeat = await client.get("/catalog", params={"source": f"{PROBE_PLUGIN}_audit"})
    repeat_call_ms = round((time.perf_counter() - started) * 1000, 1)
    audit_after = await client.get(f"/plugins/{PROBE_PLUGIN}_audit/audit")
    methods_after_repeat = [entry["method"] for entry in audit_after.json()["items"]]

    _write_evidence(
        "F8_first_plugin_call_blocks_and_loses_the_audit_entry",
        {
            "first_catalog_status": catalog.status_code,
            "first_catalog_ms": first_call_ms,
            "repeat_catalog_ms": repeat_call_ms,
            "audit_methods_after_first_call": methods_after_first,
            "audit_methods_after_repeat_call": methods_after_repeat,
            "first_call_journalled": "search" in methods_after_first,
        },
    )

    assert catalog.status_code == 200 and repeat.status_code == 200
    assert "search" in methods_after_first, (
        f"the first plugin call was not journalled: {methods_after_first}"
    )
    assert first_call_ms < 5_000, f"first plugin-backed catalog call took {first_call_ms} ms"
