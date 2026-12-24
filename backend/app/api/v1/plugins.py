"""Plugin endpoints (``docs/CONTRACTS.md`` section 1.8).

Mounted by ``app.api.v1.router`` (the backend imports this module optionally, so the
API works before the sandbox lands). The plugin host itself is reached through
``app.state.plugin_manager`` / ``app.state.plugin_registry``; when the application did
not wire a manager (for example a minimal test app), the dependency builds one lazily
so the endpoints stay usable - the sandbox is still the only execution path.

Error bodies follow CONTRACTS.md section 0: ``{"detail": ..., "code": ...}``. The
handlers convert :class:`PluginHostError` themselves because the global ``AppError``
handler (owned by another component) renders only ``detail``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
from fastapi.responses import JSONResponse

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.plugin_host.audit import is_secret_key
from app.plugin_host.config import PluginHostSettings, get_plugin_settings
from app.plugin_host.errors import PayloadTooLargeError, PluginHostError
from app.plugin_host.lifecycle import PluginManager
from app.plugin_host.registry import PluginRegistry

logger = get_logger("api.plugins")

router = APIRouter(prefix="/plugins", tags=["plugins"])

#: Maximum accepted module upload (a plugin module is a small artifact).
MAX_MODULE_BYTES = 16 * 1024 * 1024
#: Maximum accepted manifest upload (CONTRACTS.md 4.1).
MAX_MANIFEST_BYTES = 32 * 1024


def error_response(exc: PluginHostError) -> JSONResponse:
    """Render a plugin-host error as ``{"detail", "code"}``."""
    headers: dict[str, str] = {}
    retry_after = getattr(exc, "retry_after", None)
    if retry_after:
        headers["Retry-After"] = str(max(1, int(retry_after) + 1))
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": exc.code},
        headers=headers or None,
    )


def build_plugin_manager(
    request: Request,
    settings: Settings | None = None,
    plugin_settings: PluginHostSettings | None = None,
) -> PluginManager:
    """Return the application's plugin manager, creating one when absent."""
    existing = getattr(request.app.state, "plugin_manager", None)
    if existing is not None:
        return existing
    app_settings = settings or getattr(request.app.state, "settings", None) or get_settings()
    host_settings = plugin_settings or get_plugin_settings()
    # Fallback path (a minimal app without the wiring in ``app.main``): still use the
    # SQL store and the backend's plugin directory, otherwise a plugin installed here
    # would vanish on restart and live in a different folder than the source registry.
    store = None
    database = getattr(request.app.state, "database", None)
    if database is not None and hasattr(database, "session_factory"):
        from app.plugin_host.store import SqlPluginStore

        store = SqlPluginStore(
            database.session_factory,
            dialect="sqlite" if app_settings.database_is_sqlite else "postgresql",
        )
    manager = PluginManager(
        settings=host_settings,
        store=store,
        plugins_dir=app_settings.plugins_path,
    )
    request.app.state.plugin_manager = manager
    request.app.state.plugin_registry = PluginRegistry(
        manager=manager, app_settings=app_settings
    )
    return manager


async def register_plugin_sources(request: Request, registry: PluginRegistry) -> int:
    """Register the loaded plugin adapters as sources of the running backend.

    ``PluginRegistry.load_enabled()`` builds adapters but knows nothing about the
    backend's ``SourceRegistry``; without this call ``/catalog?source=<plugin>`` answers
    ``404 source_not_found`` even though the plugin is installed and enabled.
    """
    source_registry = getattr(request.app.state, "registry", None)
    if source_registry is None:
        return 0
    registered = await registry.register_into(source_registry)
    if registered:
        logger.info("registered %d plugin source(s) into the source registry", registered)
    return registered


def disable_plugin_source(request: Request, plugin_id: str) -> None:
    """Stop serving a disabled/uninstalled plugin from the source registry."""
    source_registry = getattr(request.app.state, "registry", None)
    if source_registry is None:
        return
    try:
        source_registry.enable(plugin_id, False)
    except Exception:  # pragma: no cover - the adapter may never have been registered
        logger.debug("plugin %s was not registered as a source", plugin_id)


def get_plugin_manager(request: Request) -> PluginManager:
    """FastAPI dependency returning the plugin manager."""
    return build_plugin_manager(request)


def get_plugin_registry(request: Request) -> PluginRegistry:
    """FastAPI dependency returning the plugin registry."""
    build_plugin_manager(request)
    return request.app.state.plugin_registry


async def _read_upload(upload: UploadFile, *, limit: int, label: str) -> bytes:
    """Read an upload with a hard size ceiling."""
    data = await upload.read()
    if len(data) > limit:
        raise PayloadTooLargeError(
            f"{label} is {len(data)} bytes; the limit is {limit} bytes"
        )
    return data


# --------------------------------------------------------------------- registry
@router.get("")
async def list_plugins(
    manager: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """``GET /plugins`` - the plugin registry."""
    records = await manager.list_records()
    return {"items": [record.to_dict() for record in records], "total": len(records)}


@router.post("/install", status_code=201)
async def install_plugin(
    manifest: UploadFile = File(..., description="manifest.json"),
    module: UploadFile = File(..., description="module.wasm or index.js"),
    manager: PluginManager = Depends(get_plugin_manager),
) -> Any:
    """``POST /plugins/install`` - validate, verify and store a plugin."""
    try:
        manifest_bytes = await _read_upload(
            manifest, limit=MAX_MANIFEST_BYTES, label="manifest.json"
        )
        module_bytes = await _read_upload(
            module, limit=MAX_MODULE_BYTES, label=module.filename or "module"
        )
        record = await manager.install(
            manifest_bytes,
            module_bytes,
            module_name=module.filename or None,
            source=manifest.filename or "manifest.json",
        )
    except PluginHostError as exc:
        return error_response(exc)
    return record.to_dict()


@router.post("/reload")
async def reload_plugins(
    request: Request,
    registry: PluginRegistry = Depends(get_plugin_registry),
) -> dict[str, Any]:
    """``POST /plugins/reload`` - re-read the plugin directory and wire the sources."""
    adapters = await registry.reload()
    # Registering is the fix for QA gap F-2; the response body keeps its documented
    # shape (``{"items", "total"}``) and the count is only logged.
    await register_plugin_sources(request, registry)
    return {"items": [adapter.id for adapter in adapters], "total": len(adapters)}


# ------------------------------------------------------------------- one plugin
@router.get("/{plugin_id}")
async def get_plugin(
    plugin_id: str, manager: PluginManager = Depends(get_plugin_manager)
) -> Any:
    """``GET /plugins/{id}`` - card, manifest and the tail of the audit journal."""
    try:
        record = await manager.require(plugin_id)
        audit = await manager.audit_entries(plugin_id, limit=50)
    except PluginHostError as exc:
        return error_response(exc)
    payload = record.to_dict()
    payload["audit"] = [entry.to_dict() for entry in audit]
    return payload


@router.post("/{plugin_id}/validate")
async def validate_plugin(
    plugin_id: str,
    manifest: UploadFile = File(...),
    module: UploadFile | None = File(default=None),
    manager: PluginManager = Depends(get_plugin_manager),
) -> Any:
    """Validate an uploaded manifest against the running host (no persistence)."""
    try:
        manifest_bytes = await _read_upload(
            manifest, limit=MAX_MANIFEST_BYTES, label="manifest.json"
        )
        module_bytes = (
            await _read_upload(module, limit=MAX_MODULE_BYTES, label="module")
            if module is not None
            else None
        )
        parsed = await manager.validate(
            manifest_bytes, module_bytes, source=manifest.filename or "manifest.json"
        )
    except PluginHostError as exc:
        return error_response(exc)
    return {
        "id": parsed.id,
        "version": parsed.version,
        "apiVersion": parsed.api_version,
        "runtime": parsed.runtime,
        "allowedDomains": list(parsed.allowed_domains),
        "permissions": list(parsed.permissions),
        "valid": True,
    }


@router.post("/{plugin_id}/enable")
async def enable_plugin(
    request: Request,
    plugin_id: str,
    manager: PluginManager = Depends(get_plugin_manager),
    registry: PluginRegistry = Depends(get_plugin_registry),
) -> Any:
    """``POST /plugins/{id}/enable`` - re-verify the hash, enable and register it."""
    try:
        record = await manager.enable(plugin_id)
    except PluginHostError as exc:
        return error_response(exc)
    await register_plugin_sources(request, registry)
    return record.to_dict()


@router.post("/{plugin_id}/disable")
async def disable_plugin(
    request: Request,
    plugin_id: str,
    manager: PluginManager = Depends(get_plugin_manager),
) -> Any:
    """``POST /plugins/{id}/disable``."""
    try:
        record = await manager.disable(plugin_id)
    except PluginHostError as exc:
        return error_response(exc)
    disable_plugin_source(request, plugin_id)
    return record.to_dict()


@router.post("/{plugin_id}/update")
async def update_plugin(
    request: Request,
    plugin_id: str,
    manifest: UploadFile = File(...),
    module: UploadFile = File(...),
    manager: PluginManager = Depends(get_plugin_manager),
    registry: PluginRegistry = Depends(get_plugin_registry),
) -> Any:
    """``POST /plugins/{id}/update`` - only a strictly higher semver is accepted."""
    try:
        manifest_bytes = await _read_upload(
            manifest, limit=MAX_MANIFEST_BYTES, label="manifest.json"
        )
        module_bytes = await _read_upload(
            module, limit=MAX_MODULE_BYTES, label=module.filename or "module"
        )
        record = await manager.update(
            plugin_id,
            manifest_bytes,
            module_bytes,
            module_name=module.filename or None,
            source=manifest.filename or "manifest.json",
        )
    except PluginHostError as exc:
        return error_response(exc)
    await register_plugin_sources(request, registry)
    return record.to_dict()


@router.delete("/{plugin_id}", status_code=204)
async def uninstall_plugin(
    request: Request,
    plugin_id: str,
    manager: PluginManager = Depends(get_plugin_manager),
) -> Response:
    """``DELETE /plugins/{id}``."""
    try:
        await manager.uninstall(plugin_id)
    except PluginHostError as exc:
        return error_response(exc)
    disable_plugin_source(request, plugin_id)
    return Response(status_code=204)


@router.post("/{plugin_id}/check")
async def check_plugin(
    plugin_id: str, manager: PluginManager = Depends(get_plugin_manager)
) -> Any:
    """``POST /plugins/{id}/check`` - health probe."""
    try:
        await manager.require(plugin_id)
    except PluginHostError as exc:
        return error_response(exc)
    return await manager.check(plugin_id)


# ------------------------------------------------------------------ config
@router.get("/{plugin_id}/config")
async def get_plugin_config(
    plugin_id: str, manager: PluginManager = Depends(get_plugin_manager)
) -> Any:
    """``GET /plugins/{id}/config`` - **never** returns a secret value.

    Keys declared secret (or named like a secret) are reported with ``is_secret=true``
    and no ``value``, so the UI can render the field without leaking it.
    """
    try:
        record = await manager.require(plugin_id)
        public = await manager.public_config(plugin_id)
        full = await manager.config_entries(plugin_id)
    except PluginHostError as exc:
        return error_response(exc)
    entries: list[dict[str, Any]] = []
    for key, entry in sorted(full.items()):
        if entry.is_secret or is_secret_key(key):
            entries.append(
                {"key": key, "is_secret": True, "configured": entry.value is not None}
            )
        else:
            entries.append({"key": key, "is_secret": False, "value": public.get(key)})
    return {
        "id": record.id,
        "configSchema": record.manifest.get("configSchema") or {},
        "entries": entries,
        "values": public,
    }


@router.post("/{plugin_id}/config")
async def set_plugin_config(
    plugin_id: str,
    payload: dict[str, Any],
    manager: PluginManager = Depends(get_plugin_manager),
) -> Any:
    """``POST /plugins/{id}/config`` - write ``plugin_configs`` / ``secrets`` rows.

    Body: ``{"values": {...}, "secretKeys": ["token"]}`` (a bare mapping is accepted
    as ``values``).
    """
    values = payload.get("values")
    if not isinstance(values, dict):
        values = {key: value for key, value in payload.items() if key != "secretKeys"}
    secret_keys = payload.get("secretKeys")
    try:
        stored = await manager.set_config(
            plugin_id,
            values,
            secret_keys=set(secret_keys) if isinstance(secret_keys, list) else None,
        )
    except PluginHostError as exc:
        return error_response(exc)
    return {"id": plugin_id, "values": stored}


# ------------------------------------------------------------------- audit
@router.get("/{plugin_id}/audit")
async def plugin_audit(
    plugin_id: str,
    limit: int = 100,
    manager: PluginManager = Depends(get_plugin_manager),
) -> Any:
    """``GET /plugins/{id}/audit`` - calls, network activity and errors."""
    try:
        await manager.require(plugin_id)
        entries = await manager.audit_entries(plugin_id, limit=max(1, min(1000, limit)))
    except PluginHostError as exc:
        return error_response(exc)
    return {"items": [entry.to_dict() for entry in entries], "total": len(entries)}
