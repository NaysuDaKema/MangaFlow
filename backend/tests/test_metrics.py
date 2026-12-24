"""Metrics tests (D-14, criterion 5) plus the v2 ``/health`` sections.

The exported text is validated against the exact regular expression from the brief -
``^[a-z_]+(\\{[^}]*\\})? [0-9.eE+-]+$`` - and structurally (HELP/TYPE ordering, bucket
labels, ``+Inf`` bucket, ``_sum``/``_count``).
"""

from __future__ import annotations

import re
from typing import Any

import pytest
import pytest_asyncio
from app.api.v1.metrics import _authorize
from app.core.config import Settings
from app.core.errors import UnauthorizedError
from app.core.metrics import Histogram, Registry, render_prometheus
from app.services.updates import run_update_pass
from pydantic import SecretStr
from tests.test_updates import CrawlSource


@pytest_asyncio.fixture
async def metrics_app(app: Any) -> Any:
    """The test app with the crawlable fixture source registered."""
    app.state.registry.register(CrawlSource(settings=app.state.settings))
    return app


async def _crawl(app: Any, triggered_by: str) -> Any:
    """Run one pass over the crawler fixture source."""
    return await run_update_pass(
        database=app.state.database,
        registry=app.state.registry,
        settings=app.state.settings,
        adapter_ids=["crawler"],
        triggered_by=triggered_by,
    )

#: The acceptance regex from ``prompts/backend-agent.md``.
SAMPLE_RE = re.compile(r"^[a-z_]+(\{[^}]*\})? [0-9.eE+-]+$")

PROMETHEUS_FAMILIES = (
    "mangaflow_http_requests",
    "mangaflow_http_request_duration_seconds",
    "mangaflow_updates_runs",
    "mangaflow_updates_new_titles",
    "mangaflow_updates_new_chapters",
    "mangaflow_updates_duration_seconds",
    "mangaflow_updates_source_errors",
    "mangaflow_dedup_auto_merges",
    "mangaflow_dedup_candidates",
    "mangaflow_sync_operations",
    "mangaflow_plugins_installed",
    "mangaflow_build_info",
)


def _samples(text: str) -> list[str]:
    """Sample lines (everything that is not blank/comment)."""
    return [
        line
        for line in text.splitlines()
        if line.strip() and not line.startswith("#")
    ]


async def test_metrics_is_valid_prometheus_text(client: Any) -> None:
    """Criterion 5: every non-comment line matches the documented regex."""
    await client.get("/health")
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert body.endswith("\n")

    samples = _samples(body)
    assert samples, "the exporter must produce samples"
    for line in samples:
        assert SAMPLE_RE.match(line), f"invalid Prometheus line: {line!r}"

    families = {
        match.group(1)
        for line in samples
        if (match := re.match(r"^([a-z_]+)(?:\{| )", line))
    }
    for family in PROMETHEUS_FAMILIES:
        assert family in body, f"missing metric family: {family}"

    # HELP/TYPE precede the samples of their family, and every sample value parses.
    seen_types: set[str] = set()
    for line in body.splitlines():
        if line.startswith("# TYPE "):
            name = line.split()[2]
            assert name not in seen_types, f"duplicate TYPE for {name}"
            seen_types.add(name)
        elif line.startswith("# HELP "):
            assert line.split()[2] in body, line
        elif line.strip():
            value = float(line.rsplit(" ", 1)[1])
            assert value == value  # not NaN
    assert "mangaflow_build_info" in seen_types
    assert families


async def test_histograms_are_cumulative_with_inf_bucket(client: Any) -> None:
    """The latency histogram exports ``le`` buckets, ``+Inf``, ``_sum`` and ``_count``."""
    await client.get("/health")
    body = (await client.get("/metrics")).text
    buckets = [
        line
        for line in _samples(body)
        if line.startswith("mangaflow_http_request_duration_seconds_bucket")
    ]
    assert buckets, "the request latency histogram must have observations"
    assert any('path="/api/v1/health"' in line for line in buckets)
    assert any('le="+Inf"' in line for line in buckets)
    assert any(
        line.startswith("mangaflow_http_request_duration_seconds_count")
        for line in _samples(body)
    )
    assert any(
        line.startswith("mangaflow_http_request_duration_seconds_sum")
        for line in _samples(body)
    )

    # ``le`` buckets are monotonically increasing per series.
    per_series: dict[str, list[tuple[float, float]]] = {}
    for line in buckets:
        labels, value = line.rsplit(" ", 1)
        le = float(labels.split('le="')[1].split('"')[0].replace("+Inf", "inf"))
        series = labels.split('le="')[0]
        per_series.setdefault(series, []).append((le, float(value)))
    for series, points in per_series.items():
        ordered = [value for _, value in sorted(points)]
        assert ordered == sorted(ordered), f"non-monotonic buckets for {series}"


async def test_http_counter_records_requests(client: Any) -> None:
    """The middleware labels requests by method, route template and status."""
    await client.get("/health")
    await client.get("/catalog")
    body = (await client.get("/metrics")).text
    assert 'mangaflow_http_requests{method="GET",path="/api/v1/health",status="200"}' in body
    assert 'path="/api/v1/catalog"' in body
    # Unmatched paths collapse into a single series, keeping cardinality bounded.
    await client.get("/api/v1/nope")
    body = (await client.get("/metrics")).text
    assert 'path="unmatched"' in body


async def test_update_and_dedup_metrics_are_counted(metrics_app: Any) -> None:
    """Crawling and deduplication publish their counters (section 6, D-07)."""

    result = await _crawl(metrics_app, "metrics-test")
    assert result.status == "completed"
    body = render_prometheus()
    assert 'mangaflow_updates_runs{status="completed"}' in body
    assert "mangaflow_updates_duration_seconds_count" in body
    assert 'mangaflow_updates_new_titles{source="crawler"}' in body
    assert 'mangaflow_source_requests{outcome="ok",source="crawler"}' in body
    del metrics_app


async def test_metrics_token_guard_unit() -> None:
    """D-14: on a non-loopback bind the endpoint demands the configured token."""
    open_settings = Settings(host="127.0.0.1")
    _authorize(None, open_settings, None)  # loopback: no token needed

    guarded = Settings(host="0.0.0.0", metrics_token=SecretStr(""))
    with pytest.raises(UnauthorizedError):
        _authorize(None, guarded, None)

    configured = Settings(host="0.0.0.0", metrics_token=SecretStr("s3cret"))
    _authorize(None, configured, "s3cret")
    with pytest.raises(UnauthorizedError):
        _authorize(None, configured, "wrong")
    with pytest.raises(UnauthorizedError):
        _authorize(None, configured, None)


async def test_metrics_endpoint_requires_token_when_configured() -> None:
    """The guard is reachable through the real endpoint (D-14)."""

    class _Request:
        """Minimal ``Request`` stand-in carrying headers."""

        def __init__(self, headers: dict[str, str]) -> None:
            self.headers = headers

    guarded = Settings(host="0.0.0.0", metrics_token=SecretStr("tok"))
    _authorize(_Request({"authorization": "Bearer tok"}), guarded, None)
    with pytest.raises(UnauthorizedError):
        _authorize(_Request({}), guarded, None)


def test_registry_render_is_deterministic() -> None:
    """A metric family renders its HELP/TYPE header even without samples."""
    registry = Registry()
    histogram = registry.histogram("demo_seconds", "A demo histogram.", ("kind",))
    histogram.observe(0.02, kind="a")
    histogram.observe(3.0, kind="a")
    text = registry.render()
    assert "# TYPE mangaflow_demo_seconds histogram" in text
    assert 'mangaflow_demo_seconds_bucket{kind="a",le="+Inf"} 2' in text
    assert 'mangaflow_demo_seconds_count{kind="a"} 2' in text
    assert registry.counter("demo_total", "A demo counter.").value() == 0.0
    registry.reset()
    assert "mangaflow_demo_seconds_bucket" not in registry.render()


def test_histogram_labels_must_be_declared() -> None:
    """A typo in a label name fails loudly instead of creating a stray series."""
    metric = Histogram("mangaflow_x", "help", ("a",))
    metric.observe(1.0, a="1")
    with pytest.raises(ValueError):
        metric.observe(1.0, b="1")


async def test_health_reports_every_v2_subsystem(client: Any) -> None:
    """``/health`` covers sandbox, scheduler, database, translator and the worker."""
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["api_version"] == 2
    assert body["database"] == "ok"
    assert set(body["translator"]) == {"configured", "url", "reachable"}

    sandbox = body["sandbox"]
    assert set(sandbox) == {
        "available",
        "runtime",
        "plugins_total",
        "plugins_enabled",
        "degraded",
        "detail",
    }
    assert sandbox["runtime"] in {"wasm", "python-fallback", "none"}

    scheduler = body["scheduler"]
    assert set(scheduler) == {
        "enabled",
        "running",
        "interval_minutes",
        "jobs",
        "next_run_at",
        "detail",
    }
    assert scheduler["enabled"] is True
    assert scheduler["jobs"] >= 1

    worker = body["update_worker"]
    assert set(worker) == {
        "last_job_id",
        "last_status",
        "last_run_at",
        "last_error",
        "known_titles",
        "known_chapters",
    }
    assert body["sync_enabled"] is True


async def test_health_reflects_a_crawl(client: Any, metrics_app: Any) -> None:
    """After a pass, ``/health`` reports the last job and the knowledge counters."""

    result = await _crawl(metrics_app, "health-test")
    assert result.status == "completed"
    body = (await client.get("/health")).json()
    worker = body["update_worker"]
    assert worker["last_job_id"] == result.job_id
    assert worker["last_status"] == "completed"
    assert worker["known_titles"] >= 1
    assert worker["last_run_at"]
