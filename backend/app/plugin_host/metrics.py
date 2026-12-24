"""Minimal Prometheus counters for the plugin host.

``GET /metrics`` (owned by the API layer) can merge :meth:`PluginMetrics.render`
into its output; the counters are also what the isolation tests assert on.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class PluginMetrics:
    """Thread-safe counters keyed by plugin id and outcome."""

    calls_total: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    errors_total: dict[tuple[str, str], int] = field(
        default_factory=lambda: defaultdict(int)
    )
    network_requests_total: dict[str, int] = field(
        default_factory=lambda: defaultdict(int)
    )
    network_bytes_total: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    degraded_total: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    calls_duration_ms_total: dict[str, int] = field(
        default_factory=lambda: defaultdict(int)
    )
    fuel_used_total: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record_call(
        self, plugin_id: str, *, duration_ms: int, fuel: int | None = None
    ) -> None:
        """Count one plugin call and its CPU/duration cost."""
        with self._lock:
            self.calls_total[plugin_id] += 1
            self.calls_duration_ms_total[plugin_id] += max(0, int(duration_ms))
            if fuel:
                self.fuel_used_total[plugin_id] += int(fuel)

    def record_error(self, plugin_id: str, code: str) -> None:
        """Count one failed plugin call by error code."""
        with self._lock:
            self.errors_total[(plugin_id, code)] += 1

    def record_network(self, plugin_id: str, *, bytes_in: int = 0) -> None:
        """Count one outbound request and its payload size."""
        with self._lock:
            self.network_requests_total[plugin_id] += 1
            self.network_bytes_total[plugin_id] += max(0, int(bytes_in))

    def record_degraded(self, plugin_id: str) -> None:
        """Count one transition to ``degraded``."""
        with self._lock:
            self.degraded_total[plugin_id] += 1

    def snapshot(self) -> dict[str, object]:
        """Plain-data view for the API and for tests."""
        with self._lock:
            return {
                "calls_total": dict(self.calls_total),
                "errors_total": {
                    f"{plugin}:{code}": value
                    for (plugin, code), value in self.errors_total.items()
                },
                "network_requests_total": dict(self.network_requests_total),
                "network_bytes_total": dict(self.network_bytes_total),
                "degraded_total": dict(self.degraded_total),
                "fuel_used_total": dict(self.fuel_used_total),
            }

    def render(self) -> str:
        """Prometheus text exposition for the plugin-host metrics."""
        lines: list[str] = [
            "# HELP mangaflow_plugin_calls_total Plugin sandbox calls.",
            "# TYPE mangaflow_plugin_calls_total counter",
        ]
        with self._lock:
            for plugin_id, value in sorted(self.calls_total.items()):
                lines.append(
                    f'mangaflow_plugin_calls_total{{plugin="{plugin_id}"}} {value}'
                )
            lines += [
                "# HELP mangaflow_plugin_errors_total Failed plugin calls.",
                "# TYPE mangaflow_plugin_errors_total counter",
            ]
            for (plugin_id, code), value in sorted(self.errors_total.items()):
                lines.append(
                    "mangaflow_plugin_errors_total"
                    f'{{plugin="{plugin_id}",code="{code}"}} {value}'
                )
            lines += [
                "# HELP mangaflow_plugin_degraded_total Plugins marked degraded.",
                "# TYPE mangaflow_plugin_degraded_total counter",
            ]
            for plugin_id, value in sorted(self.degraded_total.items()):
                lines.append(
                    f'mangaflow_plugin_degraded_total{{plugin="{plugin_id}"}} {value}'
                )
            lines += [
                "# HELP mangaflow_plugin_network_requests_total host.fetch calls.",
                "# TYPE mangaflow_plugin_network_requests_total counter",
            ]
            for plugin_id, value in sorted(self.network_requests_total.items()):
                lines.append(
                    "mangaflow_plugin_network_requests_total"
                    f'{{plugin="{plugin_id}"}} {value}'
                )
        return "\n".join(lines) + "\n"
