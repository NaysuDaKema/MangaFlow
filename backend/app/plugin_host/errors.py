"""Plugin-host error hierarchy.

Every error carries the ``code`` from ``docs/CONTRACTS.md`` section 0 so the API layer
can render ``{"detail": ..., "code": ...}`` without translating anything.
"""

from __future__ import annotations


class PluginHostError(Exception):
    """Base class for expected plugin-host failures."""

    status_code: int = 500
    code: str = "plugin_error"
    default_detail: str = "Plugin host error"

    def __init__(self, detail: str | None = None, *, plugin_id: str | None = None) -> None:
        self.detail = detail or self.default_detail
        self.plugin_id = plugin_id
        super().__init__(self.detail)


# --------------------------------------------------------------------------- 4xx
class ManifestInvalidError(PluginHostError):
    """400 - the manifest is malformed or violates a documented rule."""

    status_code = 400
    code = "bad_request"
    default_detail = "Invalid plugin manifest"


class ManifestTooLargeError(PluginHostError):
    """413 - the manifest exceeds the 32 KiB limit (CONTRACTS.md 4.1)."""

    status_code = 413
    code = "payload_too_large"
    default_detail = "Plugin manifest is too large"


class PayloadTooLargeError(PluginHostError):
    """413 - an uploaded artifact exceeds its size limit."""

    status_code = 413
    code = "payload_too_large"
    default_detail = "Uploaded file is too large"


class ResponseTooLargeError(PluginHostError):
    """413 - a ``host.fetch`` response exceeded ``MANGAFLOW_PLUGIN_MAX_RESPONSE_BYTES``."""

    status_code = 413
    code = "payload_too_large"
    default_detail = "Plugin fetch response is too large"


class AbiViolationError(PluginHostError):
    """400 - the module does not implement the documented ABI (CONTRACTS.md 4.2/4.3)."""

    status_code = 400
    code = "bad_request"
    default_detail = "Plugin module violates the sandbox ABI"


class DomainNotAllowedError(PluginHostError):
    """403 - the plugin tried to reach a domain outside ``allowedDomains``."""

    status_code = 403
    code = "forbidden"
    default_detail = "Domain is not allowed for this plugin"


class FetchRequestError(PluginHostError):
    """400 - ``host.fetch`` was called with a malformed request."""

    status_code = 400
    code = "bad_request"
    default_detail = "Invalid plugin fetch request"


class PluginForbiddenError(PluginHostError):
    """403 - the plugin lacks the permission required for the operation."""

    status_code = 403
    code = "forbidden"
    default_detail = "Plugin permission denied"


class PluginNotFoundError(PluginHostError):
    """404 - unknown plugin id."""

    status_code = 404
    code = "plugin_not_found"
    default_detail = "Plugin not found"


class PluginVersionMismatchError(PluginHostError):
    """409 - ``apiVersion`` is not compatible with the host (D-16)."""

    status_code = 409
    code = "plugin_version_mismatch"
    default_detail = "Plugin API version is not supported"


class IntegrityMismatchError(PluginHostError):
    """409 - the module hash does not match ``integrityHash``."""

    status_code = 409
    code = "integrity_mismatch"
    default_detail = "Plugin module integrity check failed"


class PluginConflictError(PluginHostError):
    """409 - install/update conflicts (already installed, lower version, ...)."""

    status_code = 409
    code = "conflict"
    default_detail = "Plugin conflict"


class PluginRateLimitedError(PluginHostError):
    """429 - the plugin exceeded its per-minute network budget."""

    status_code = 429
    code = "rate_limited"
    default_detail = "Plugin network rate limit exceeded"

    def __init__(self, detail: str | None = None, *, retry_after: float = 1.0,
                 plugin_id: str | None = None) -> None:
        self.retry_after = max(1.0, retry_after)
        super().__init__(detail, plugin_id=plugin_id)


# --------------------------------------------------------------------------- 5xx
class PluginDegradedError(PluginHostError):
    """503 - the plugin is marked ``degraded`` and refuses further calls."""

    status_code = 503
    code = "plugin_degraded"
    default_detail = "Plugin is degraded"


class PluginTimeoutError(PluginHostError):
    """503 - the plugin exceeded its per-call time budget (epoch interruption)."""

    status_code = 503
    code = "plugin_timeout"
    default_detail = "Plugin call timed out"


class PluginOutOfMemoryError(PluginHostError):
    """503 - the plugin exceeded the memory limit of its instance."""

    status_code = 503
    code = "plugin_out_of_memory"
    default_detail = "Plugin exceeded its memory limit"


class PluginFuelExhaustedError(PluginHostError):
    """503 - the plugin exhausted its CPU budget (fuel metering)."""

    status_code = 503
    code = "plugin_fuel_exhausted"
    default_detail = "Plugin exhausted its CPU budget"


class PluginTrapError(PluginHostError):
    """502 - the plugin trapped (panic, out-of-bounds access, ...)."""

    status_code = 502
    code = "plugin_trap"
    default_detail = "Plugin trapped"


class SandboxUnavailableError(PluginHostError):
    """503 - ``wasmtime`` (or the QuickJS WASM runtime) is not installed."""

    status_code = 503
    code = "sandbox_unavailable"
    default_detail = "Plugin sandbox is unavailable"


class PluginSchemaMismatchError(PluginHostError):
    """500 - the database schema differs from ``docs/CONTRACTS.md`` section 5.

    Raised by :meth:`app.plugin_host.store.SqlPluginStore.verify_schema` and on first
    use of a SQL store: the plugin host never creates the tables it writes to, so a
    divergence between the backend's ORM/Alembic schema and the host's expectation
    must fail loudly instead of losing rows or raising a driver-level error.
    """

    status_code = 500
    code = "plugin_schema_mismatch"
    default_detail = "Plugin database schema does not match the contract"
