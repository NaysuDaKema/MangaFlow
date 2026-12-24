"""Application error hierarchy and FastAPI exception handlers.

Every mapped error surfaces as ``{"detail": "<human readable>", "code": "<machine>"}``
with the status codes documented in ``docs/CONTRACTS.md`` section 0.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("mangaflow.errors")


class AppError(Exception):
    """Base class for expected, mapped application errors."""

    status_code: int = 500
    code: str = "internal_error"
    default_detail: str = "Internal server error"

    def __init__(
        self,
        detail: str | None = None,
        *,
        status_code: int | None = None,
        code: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.detail = detail or self.default_detail
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code
        self.headers = headers or {}
        super().__init__(self.detail)

    def to_response(self) -> JSONResponse:
        """Render this error as a FastAPI-style JSON response."""
        return JSONResponse(
            status_code=self.status_code,
            content={"detail": self.detail, "code": self.code},
            headers=self.headers or None,
        )


# --------------------------------------------------------------------------- 4xx
class BadRequestError(AppError):
    """400 - malformed filter, invalid id or blocked request."""

    status_code = 400
    code = "bad_request"
    default_detail = "Bad request"


class InvalidGlobalIdError(BadRequestError):
    """400 - a global id could not be parsed."""

    code = "invalid_global_id"
    default_detail = "Malformed global id, expected '<source_id>:<native_id>'"


class SSRFBlockedError(BadRequestError):
    """400 - the requested upstream URL is not allowed (SSRF guard)."""

    code = "blocked_url"
    default_detail = "URL is not allowed"


class ApiMajorVersionError(BadRequestError):
    """400 - the client speaks an incompatible MAJOR API version."""

    code = "bad_request"
    default_detail = "Unsupported API version"


class UnauthorizedError(AppError):
    """401 - missing or invalid bearer token."""

    status_code = 401
    code = "unauthorized"
    default_detail = "Authentication required"

    def __init__(self, detail: str | None = None, **kwargs: Any) -> None:
        headers = kwargs.pop("headers", None) or {"WWW-Authenticate": "Bearer"}
        super().__init__(detail, headers=headers, **kwargs)


class NotFoundError(AppError):
    """404 - unknown title, chapter, source or translation hash."""

    status_code = 404
    code = "not_found"
    default_detail = "Not found"


class SourceNotFoundError(NotFoundError):
    """404 - unknown source id."""

    code = "source_not_found"


class TranslationNotFoundError(NotFoundError):
    """404 - unknown or evicted translation hash."""

    code = "translation_not_found"
    default_detail = "Translation not found"


class ConflictError(AppError):
    """409 - source disabled or requiring configuration."""

    status_code = 409
    code = "conflict"
    default_detail = "Conflict"


class SyncConflictError(ConflictError):
    """409 - a sync precondition failed or a record is in conflict."""

    code = "conflict"
    default_detail = "Sync conflict: resolve it with POST /sync/resolve"


class PluginVersionMismatchError(ConflictError):
    """409 - the plugin's ``apiVersion`` MAJOR does not match the host (D-16)."""

    code = "plugin_version_mismatch"
    default_detail = "Plugin API version is not supported"


class IntegrityMismatchError(ConflictError):
    """409 - the module hash does not match ``integrityHash``."""

    code = "integrity_mismatch"
    default_detail = "Plugin integrity hash does not match the module"


class ForbiddenError(AppError):
    """403 - the plugin is not allowed to reach a domain / the action is blocked."""

    status_code = 403
    code = "forbidden"
    default_detail = "Forbidden"


class PayloadTooLargeError(AppError):
    """413 - the uploaded body or page exceeds the configured limit."""

    status_code = 413
    code = "payload_too_large"
    default_detail = "Payload too large"


class ValidationFailedError(AppError):
    """422 - a structurally invalid payload that pydantic itself cannot catch.

    Used for the sync envelope invariant (``docs/CONTRACTS.md`` section 8.2): a record
    carrying a ``token``/``secret``/``password``/``cookie``/``key`` field.
    """

    status_code = 422
    code = "validation_error"
    default_detail = "Validation error"


class SourceDisabledError(ConflictError):
    """409 - the source exists but is disabled."""

    code = "source_disabled"


class SourceConfigRequiredError(ConflictError):
    """409 - the source needs configuration before it can be used."""

    code = "source_config_required"


class RateLimitedError(AppError):
    """429 - client exceeded the configured rate limit."""

    status_code = 429
    code = "rate_limited"
    default_detail = "Rate limit exceeded"

    def __init__(self, retry_after: float = 1.0, detail: str | None = None) -> None:
        import math

        seconds = max(1, int(math.ceil(retry_after)))
        super().__init__(
            detail or f"Rate limit exceeded. Retry after {seconds} s.",
            headers={"Retry-After": str(seconds)},
        )


# --------------------------------------------------------------------------- 5xx
class UpstreamError(AppError):
    """502 - an upstream source or the translation provider failed."""

    status_code = 502
    code = "upstream_error"
    default_detail = "Upstream service failed"


class ServiceUnavailableError(AppError):
    """503 - circuit breaker open or a required subsystem is unreachable."""

    status_code = 503
    code = "service_unavailable"
    default_detail = "Service unavailable"


class CircuitOpenError(ServiceUnavailableError):
    """503 - the per-source circuit breaker is open."""

    code = "source_unavailable"


class TranslatorUnavailableError(ServiceUnavailableError):
    """503 - the translation worker could not be reached."""

    code = "translator_unavailable"
    default_detail = "Translation worker is unreachable"


class SandboxUnavailableError(ServiceUnavailableError):
    """503 - the plugin host / sandbox is not available."""

    code = "sandbox_unavailable"
    default_detail = "Plugin sandbox is unavailable"


def install_exception_handlers(app: FastAPI) -> None:
    """Register the ``AppError`` and catch-all handlers on ``app``."""

    @app.exception_handler(AppError)
    async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.warning(
                "request failed: %s %s -> %s (%s)",
                request.method,
                request.url.path,
                exc.status_code,
                exc.detail,
            )
        return exc.to_response()

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "unhandled error on %s %s", request.method, request.url.path
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "code": "internal_error"},
        )
