"""``GET /health`` contract checks."""

from __future__ import annotations


async def test_health_matches_contract(client) -> None:
    """The health payload has every documented field."""
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"]
    assert isinstance(body["uptime_s"], int | float)
    assert body["database"] == "ok"
    assert body["sources_total"] >= 1
    assert body["sources_enabled"] >= 1
    translator = body["translator"]
    assert set(translator) == {"configured", "url", "reachable"}
    assert translator["configured"] is True
    assert translator["reachable"] is False  # no worker in the test environment


async def test_health_alias_without_api_prefix(client) -> None:
    """The unversioned probe alias answers too (container health checks)."""
    response = await client.get("http://test/health")
    assert response.status_code == 200
    assert response.json()["database"] == "ok"
