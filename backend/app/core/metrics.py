"""Prometheus text-format metrics exporter (D-14).

A deliberately small, dependency-free exporter: counters, gauges and histograms with
string label sets, rendered into the Prometheus text exposition format.

Why not ``prometheus_client``: D-14 freezes the decision to ship our own exporter for
a handful of metrics (the format is textual and trivial to parse). Everything the
backend needs is one process-local :class:`Registry`; there is no multiprocess mode.

Usage::

    from app.core.metrics import counters, observe_http, render_prometheus

    counters.http_requests.inc(method="GET", path="/health", status="200")
    body = render_prometheus()

All metric names are ``mangaflow_*`` so a shared Prometheus instance can mix several
self-hosted deployments without collisions.
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

#: Prefix of every exported metric.
NAMESPACE = "mangaflow"

#: Default latency buckets (seconds) - HTTP endpoints.
HTTP_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

#: Coarser buckets for a full source-crawl pass.
UPDATE_BUCKETS: tuple[float, ...] = (0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0)

#: Buckets for fuzzy dedup scores (0..1).
SCORE_BUCKETS: tuple[float, ...] = (0.5, 0.6, 0.72, 0.8, 0.9, 0.92, 0.95, 0.99)

_LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _escape_label_value(value: str) -> str:
    """Escape a label value per the exposition format.

    ``{``/``}`` are percent-encoded on purpose: route templates such as
    ``/api/v1/plugins/{plugin_id}`` are used as the ``path`` label, and a bare ``}``
    inside a quoted value makes the line ambiguous for naive validators (and for many
    Grafana regexes). Percent-encoding keeps the value readable *and* parseable.
    """
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("{", "%7B")
        .replace("}", "%7D")
    )


def format_value(value: float) -> str:
    """Render a sample value the way Prometheus expects it."""
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return repr(float(value))


def _label_key(labels: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """Canonical, hashable form of a label set (sorted by label name)."""
    return tuple(sorted((str(key), str(value)) for key, value in labels.items()))


def _render_labels(labels: Sequence[tuple[str, str]]) -> str:
    """``{a="1",b="2"}`` (empty string when there are no labels)."""
    if not labels:
        return ""
    inner = ",".join(f'{name}="{_escape_label_value(value)}"' for name, value in labels)
    return "{" + inner + "}"


@dataclass
class Metric:
    """Common metadata of one metric family."""

    name: str
    help: str
    labelnames: tuple[str, ...] = ()

    def _validate(self, labels: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
        unknown = set(labels) - set(self.labelnames)
        if unknown:
            raise ValueError(f"metric {self.name}: unknown label(s) {sorted(unknown)}")
        missing = set(self.labelnames) - set(labels)
        if missing:
            # Missing labels are recorded as empty strings: a Prometheus series must
            # always have the same number of labels.
            labels = {**{name: "" for name in missing}, **labels}
        for name in self.labelnames:
            if not _LABEL_NAME_RE.match(name):
                raise ValueError(f"metric {self.name}: invalid label name {name!r}")
        return _label_key(labels)

    def type_line(self) -> str:
        """``# TYPE <name> <type>`` line (overridden by histograms)."""
        return f"# TYPE {self.name} counter"


class Counter(Metric):
    """Monotonically increasing counter."""

    def __init__(self, name: str, help: str = "", labelnames: Iterable[str] = ()) -> None:
        super().__init__(name=name, help=help, labelnames=tuple(labelnames))
        self._values: dict[tuple[tuple[str, str], ...], float] = {}

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        """Add ``amount`` (never negative) to the series."""
        key = self._validate(labels)
        if amount < 0:
            raise ValueError(f"counter {self.name} cannot decrease")
        self._values[key] = self._values.get(key, 0.0) + float(amount)

    def value(self, **labels: str) -> float:
        """Current value of one series (0.0 when never touched)."""
        return self._values.get(self._validate(labels), 0.0)

    def series(self) -> list[tuple[tuple[tuple[str, str], ...], float]]:
        """Every observed series (used by tests and the renderer)."""
        return sorted(self._values.items())

    def render(self) -> list[str]:
        """Exposition lines for this family."""
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} counter"]
        lines.extend(
            f"{self.name}{_render_labels(key)} {format_value(value)}"
            for key, value in self.series()
        )
        return lines


class Gauge(Metric):
    """A value that can go up and down (optionally with a setter callback)."""

    def __init__(
        self,
        name: str,
        help: str = "",
        labelnames: Iterable[str] = (),
        collector: object | None = None,
    ) -> None:
        super().__init__(name=name, help=help, labelnames=tuple(labelnames))
        self._values: dict[tuple[tuple[str, str], ...], float] = {}
        self._collector = collector

    def set(self, value: float, **labels: str) -> None:
        """Set one series to ``value``."""
        self._values[self._validate(labels)] = float(value)

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        """Increase one series."""
        key = self._validate(labels)
        self._values[key] = self._values.get(key, 0.0) + float(amount)

    def dec(self, amount: float = 1.0, **labels: str) -> None:
        """Decrease one series."""
        self.inc(-amount, **labels)

    def value(self, **labels: str) -> float:
        """Current value of one series."""
        return self._values.get(self._validate(labels), 0.0)

    def series(self) -> list[tuple[tuple[tuple[str, str], ...], float]]:
        """Every observed series."""
        return sorted(self._values.items())

    def render(self) -> list[str]:
        """Exposition lines for this family."""
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} gauge"]
        lines.extend(
            f"{self.name}{_render_labels(key)} {format_value(value)}"
            for key, value in self.series()
        )
        return lines


@dataclass
class _HistogramSeries:
    """Mutable state of one histogram series."""

    buckets: list[float] = field(default_factory=list)
    total: float = 0.0
    count: int = 0


class Histogram(Metric):
    """Cumulative histogram (``_bucket``/``_sum``/``_count`` series)."""

    def __init__(
        self,
        name: str,
        help: str = "",
        labelnames: Iterable[str] = (),
        buckets: Sequence[float] = HTTP_BUCKETS,
    ) -> None:
        super().__init__(name=name, help=help, labelnames=tuple(labelnames))
        self.buckets = tuple(sorted(float(item) for item in buckets))
        self._series: dict[tuple[tuple[str, str], ...], _HistogramSeries] = {}

    def observe(self, value: float, **labels: str) -> None:
        """Record one observation."""
        key = self._validate(labels)
        state = self._series.get(key)
        if state is None:
            state = _HistogramSeries(buckets=[0.0] * len(self.buckets))
            self._series[key] = state
        amount = float(value)
        for index, bound in enumerate(self.buckets):
            if amount <= bound:
                state.buckets[index] += 1.0
        state.total += amount
        state.count += 1

    def series(self) -> list[tuple[tuple[tuple[str, str], ...], _HistogramSeries]]:
        """Every observed series."""
        return sorted(self._series.items())

    def count(self, **labels: str) -> int:
        """Number of observations of one series."""
        state = self._series.get(self._validate(labels))
        return state.count if state is not None else 0

    def render(self) -> list[str]:
        """Exposition lines for this family."""
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        for key, state in self.series():
            for index, bound in enumerate(self.buckets):
                bucket_labels = (*key, ("le", format_value(bound)))
                lines.append(
                    f"{self.name}_bucket{_render_labels(bucket_labels)} "
                    f"{format_value(state.buckets[index])}"
                )
            inf_labels = (*key, ("le", "+Inf"))
            lines.append(
                f"{self.name}_bucket{_render_labels(inf_labels)} {format_value(state.count)}"
            )
            lines.append(f"{self.name}_sum{_render_labels(key)} {format_value(state.total)}")
            lines.append(f"{self.name}_count{_render_labels(key)} {format_value(state.count)}")
        return lines


class Registry:
    """Holds every metric family of the process and renders them together."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: dict[str, Counter] = {}
        self.gauges: dict[str, Gauge] = {}
        self.histograms: dict[str, Histogram] = {}

    def counter(self, name: str, help: str = "", labelnames: Iterable[str] = ()) -> Counter:
        """Get-or-create a counter family."""
        with self._lock:
            metric = self.counters.get(name)
            if metric is None:
                metric = Counter(_namespaced(name), help, labelnames)
                self.counters[name] = metric
            return metric

    def gauge(self, name: str, help: str = "", labelnames: Iterable[str] = ()) -> Gauge:
        """Get-or-create a gauge family."""
        with self._lock:
            metric = self.gauges.get(name)
            if metric is None:
                metric = Gauge(_namespaced(name), help, labelnames)
                self.gauges[name] = metric
            return metric

    def histogram(
        self,
        name: str,
        help: str = "",
        labelnames: Iterable[str] = (),
        buckets: Sequence[float] = HTTP_BUCKETS,
    ) -> Histogram:
        """Get-or-create a histogram family."""
        with self._lock:
            metric = self.histograms.get(name)
            if metric is None:
                metric = Histogram(_namespaced(name), help, labelnames, buckets)
                self.histograms[name] = metric
            return metric

    def render(self) -> str:
        """Render every family in the Prometheus text exposition format."""
        lines: list[str] = []
        for metric in [
            *self.counters.values(),
            *self.gauges.values(),
            *self.histograms.values(),
        ]:
            lines.extend(metric.render())
        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        """Drop every series (tests)."""
        for counter in self.counters.values():
            counter._values.clear()
        for gauge in self.gauges.values():
            gauge._values.clear()
        for histogram in self.histograms.values():
            histogram._series.clear()


def _namespaced(name: str) -> str:
    """Prefix a bare metric name with the project namespace."""
    return name if name.startswith(f"{NAMESPACE}_") else f"{NAMESPACE}_{name}"


#: Process-wide registry.
registry = Registry()


# --------------------------------------------------------------------------- #
# Metric families + thin helpers used by the middleware and the services.
# --------------------------------------------------------------------------- #
http_requests = registry.counter(
    "http_requests",
    "HTTP requests served, by method, route template and status.",
    ("method", "path", "status"),
)
http_request_duration = registry.histogram(
    "http_request_duration_seconds",
    "HTTP request latency.",
    ("method", "path"),
    buckets=HTTP_BUCKETS,
)
source_requests = registry.counter(
    "source_requests", "Adapter calls, by source and outcome.", ("source", "outcome")
)
source_errors = registry.counter(
    "updates_source_errors", "Source failures during an update pass.", ("source", "code")
)
update_runs = registry.counter(
    "updates_runs", "Update passes, by final status.", ("status",)
)
update_new_titles = registry.counter(
    "updates_new_titles", "Titles first seen during an update pass.", ("source",)
)
update_new_chapters = registry.counter(
    "updates_new_chapters", "Chapters first seen during an update pass.", ("source",)
)
update_duration = registry.histogram(
    "updates_duration_seconds", "Duration of one update pass.", buckets=UPDATE_BUCKETS
)
update_events_created = registry.counter(
    "updates_events_created", "Update feed entries generated."
)
dedup_auto_merges = registry.counter(
    "dedup_auto_merges", "Automatic title merges.", ("method",)
)
dedup_candidates = registry.counter(
    "dedup_candidates", "Fuzzy matches queued for review.", ("status",)
)
dedup_score = registry.histogram(
    "dedup_score", "Fuzzy dedup scores.", buckets=SCORE_BUCKETS
)
dedup_unmerges = registry.counter("dedup_unmerges", "Manual unmerge operations.")
sync_operations = registry.counter(
    "sync_operations", "Sync API operations.", ("op", "result")
)
sync_conflicts = registry.counter("sync_conflicts", "Sync conflicts detected.")
sync_records = registry.gauge("sync_records", "Records currently stored in sync_state.")
cache_events = registry.counter(
    "cache_events", "Cache hits, misses and evictions.", ("kind", "event")
)
plugin_calls = registry.counter(
    "plugin_calls", "Plugin invocations.", ("plugin", "outcome")
)
plugin_errors = registry.counter(
    "plugin_errors", "Plugin errors recorded in the audit log.", ("plugin", "code")
)
plugins_installed = registry.gauge("plugins_installed", "Plugins in the registry.")
plugins_enabled = registry.gauge("plugins_enabled", "Enabled plugins.")
plugins_degraded = registry.gauge("plugins_degraded", "Plugins in the degraded state.")
scheduler_jobs = registry.gauge("scheduler_jobs", "Scheduled update jobs.")
worker_last_success = registry.gauge(
    "worker_last_success_timestamp_seconds", "Unix time of the last successful update pass."
)
build_info = registry.gauge("build_info", "Build information.", ("version", "api_version"))


def observe_http(method: str, path: str, status: int, duration_s: float) -> None:
    """Record one HTTP request (called from the metrics middleware)."""
    http_requests.inc(method=method, path=path, status=str(status))
    http_request_duration.observe(duration_s, method=method, path=path)


def record_source_call(source: str, *, ok: bool) -> None:
    """Record one adapter call outcome."""
    source_requests.inc(source=source, outcome="ok" if ok else "error")


def record_source_error(source: str, code: str) -> None:
    """Record a source failure with its machine-readable reason."""
    source_errors.inc(source=source, code=code)


def record_update_run(status: str, duration_s: float) -> None:
    """Record a finished update pass."""
    update_runs.inc(status=status)
    update_duration.observe(duration_s)


def record_new_items(source: str, titles: int = 0, chapters: int = 0) -> None:
    """Record newly discovered titles/chapters for one source."""
    if titles:
        update_new_titles.inc(titles, source=source)
    if chapters:
        update_new_chapters.inc(chapters, source=source)


def record_dedup_merge(*, method: str, score: float) -> None:
    """Record an automatic merge and its score."""
    dedup_auto_merges.inc(method=method)
    dedup_score.observe(score)


def record_dedup_candidate(*, status: str, score: float) -> None:
    """Record a fuzzy candidate entering the review queue."""
    dedup_candidates.inc(status=status)
    dedup_score.observe(score)


def record_sync(op: str, result: str) -> None:
    """Record one sync API operation."""
    sync_operations.inc(op=op, result=result)


def record_cache_event(kind: str, event: str) -> None:
    """Record a cache hit/miss/eviction."""
    cache_events.inc(kind=kind, event=event)


def record_plugin_call(plugin: str, *, ok: bool, code: str | None = None) -> None:
    """Record a plugin invocation (and the error code when it failed)."""
    plugin_calls.inc(plugin=plugin, outcome="ok" if ok else "error")
    if code:
        plugin_errors.inc(plugin=plugin, code=code)


def set_plugin_counts(*, installed: int, enabled: int, degraded: int = 0) -> None:
    """Update the plugin gauges."""
    plugins_installed.set(installed)
    plugins_enabled.set(enabled)
    plugins_degraded.set(degraded)


def set_build_info(version: str, api_version: str) -> None:
    """Publish the ``build_info`` series (idempotent)."""
    build_info.set(1, version=version, api_version=api_version)


def render_prometheus() -> str:
    """Render every metric family (``GET /metrics``)."""
    return registry.render()
