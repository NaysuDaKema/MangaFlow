"""v2 schemas: plugin registry (section 1.8, 4.1)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.common import ApiModel

PluginRuntime = Literal["wasm", "js", "python"]
PluginStatus = Literal["installed", "enabled", "disabled", "degraded", "error"]


class PluginManifest(ApiModel):
    """``manifest.json`` as validated by the backend (section 4.1)."""

    apiVersion: str
    id: str
    name: str
    version: str
    author: str | None = None
    description: str | None = None
    sourceUrl: str | None = None
    allowedDomains: list[str] = Field(default_factory=list)
    integrityHash: str
    runtime: PluginRuntime = "wasm"
    entry: str = "module.wasm"
    permissions: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    contentTypes: list[str] = Field(default_factory=list)
    configSchema: dict[str, Any] = Field(default_factory=dict)
    legalNote: str | None = None


class PluginModel(ApiModel):
    """One plugin as exposed by ``GET /plugins`` (secrets are never included)."""

    id: str
    name: str
    version: str
    api_version: str
    author: str | None = None
    description: str | None = None
    source_url: str | None = None
    runtime: str
    enabled: bool = False
    builtin: bool = False
    status: PluginStatus = "installed"
    integrity_hash: str
    allowed_domains: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    installed_at: str | None = None
    updated_at: str | None = None
    last_error: str | None = None
    has_config: bool = False


class PluginList(ApiModel):
    """``GET /plugins`` response."""

    items: list[PluginModel] = Field(default_factory=list)


class PluginDetail(PluginModel):
    """``GET /plugins/{id}``: registry row plus manifest and recent audit."""

    manifest: dict[str, Any] = Field(default_factory=dict)
    config_schema: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)


class PluginInstallResponse(ApiModel):
    """``POST /plugins/install`` response."""

    ok: bool = True
    plugin: PluginModel
    integrity_verified: bool = False
    detail: str | None = None


class PluginConfigUpdate(ApiModel):
    """``POST /plugins/{id}/config`` body."""

    values: dict[str, Any] = Field(default_factory=dict)


class PluginConfigResponse(ApiModel):
    """``POST /plugins/{id}/config`` response - secret values are masked."""

    ok: bool = True
    plugin_id: str
    values: dict[str, Any] = Field(default_factory=dict)
    secret_keys: list[str] = Field(default_factory=list)


class PluginAuditEntry(ApiModel):
    """One row of ``GET /plugins/{id}/audit``."""

    id: int | None = None
    at: str | None = None
    method: str | None = None
    domain: str | None = None
    url_host: str | None = None
    status_code: int | None = None
    duration_ms: int | None = None
    fuel_used: int | None = None
    memory_peak_bytes: int | None = None
    ok: bool = True
    error_code: str | None = None
    bytes_in: int | None = None
    bytes_out: int | None = None


class PluginAuditList(ApiModel):
    """``GET /plugins/{id}/audit`` response."""

    items: list[PluginAuditEntry] = Field(default_factory=list)


class PluginCheckResponse(ApiModel):
    """``POST /plugins/{id}/check`` response."""

    id: str
    healthy: bool
    status: PluginStatus = "installed"
    latency_ms: int | None = None
    detail: str | None = None


class PluginReloadResponse(ApiModel):
    """``POST /plugins/reload`` response."""

    ok: bool = True
    loaded: int = 0
    runtime: str = "none"
    items: list[PluginModel] = Field(default_factory=list)
