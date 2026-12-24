"""HTTP client for the translation worker (``translator/``, port 8100).

Failure mapping follows ``docs/API.md``:

* worker unreachable / disabled -> ``503`` (:class:`TranslatorUnavailableError`);
* worker reachable but failing  -> ``502`` (:class:`UpstreamError`).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.config import Settings, get_settings
from app.core.errors import TranslatorUnavailableError, UpstreamError
from app.core.logging import get_logger

logger = get_logger("translator")


class _TransientUpstream(Exception):
    """Internal marker: a 5xx from the worker that is worth retrying."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"worker returned HTTP {status_code}")


@dataclass
class TranslatedBlock:
    """One translated text block reported by the worker."""

    id: int | None = None
    bbox: list[float] = field(default_factory=list)
    polygon: list[list[float]] = field(default_factory=list)
    source_text: str | None = None
    translated_text: str | None = None
    confidence: float | None = None
    angle: float | None = None
    font_size: int | None = None

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> TranslatedBlock:
        """Build a block from the worker JSON payload."""
        return cls(
            id=payload.get("id"),
            bbox=list(payload.get("bbox") or []),
            polygon=[list(point) for point in payload.get("polygon") or []],
            source_text=payload.get("source_text"),
            translated_text=payload.get("translated_text"),
            confidence=payload.get("confidence"),
            angle=payload.get("angle"),
            font_size=payload.get("font_size"),
        )


@dataclass
class TranslatedPage:
    """Result of ``POST /translate-page`` on the worker."""

    page_hash: str
    width: int | None
    height: int | None
    source_lang: str | None
    target_lang: str | None
    engine: str | None
    cached: bool
    elapsed_ms: int
    blocks: list[TranslatedBlock] = field(default_factory=list)
    image_bytes: bytes | None = None
    image_mime: str | None = None
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> TranslatedPage:
        """Build a result from the worker JSON payload (base64 PNG decoded)."""
        image_bytes: bytes | None = None
        encoded = payload.get("image_base64")
        if isinstance(encoded, str) and encoded:
            try:
                image_bytes = base64.b64decode(encoded, validate=False)
            except (ValueError, TypeError):  # pragma: no cover - defensive
                image_bytes = None
        return cls(
            page_hash=str(payload.get("page_hash") or ""),
            width=payload.get("width"),
            height=payload.get("height"),
            source_lang=payload.get("source_lang"),
            target_lang=payload.get("target_lang"),
            engine=payload.get("engine"),
            cached=bool(payload.get("cached", False)),
            elapsed_ms=int(payload.get("elapsed_ms") or 0),
            blocks=[TranslatedBlock.from_payload(item) for item in payload.get("blocks") or []],
            image_bytes=image_bytes,
            image_mime=payload.get("image_mime"),
            warnings=[str(item) for item in payload.get("warnings") or []],
        )


@dataclass
class TranslatedText:
    """Result of ``POST /translate-text`` on the worker."""

    translations: list[str]
    engine: str | None
    cached: list[bool]


class TranslatorClient:
    """Async client for the translation worker with retries and clear errors."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self._owns_client = client is None

    # ------------------------------------------------------------- plumbing
    @property
    def base_url(self) -> str:
        """Worker base URL without a trailing slash."""
        return self.settings.translator_url.rstrip("/")

    @property
    def enabled(self) -> bool:
        """True when the operator enabled the translation feature."""
        return bool(self.settings.translator_enabled)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.settings.translator_timeout,
                headers={"User-Agent": self.settings.user_agent},
            )
        return self._client

    async def aclose(self) -> None:
        """Close the underlying HTTP client when this instance owns it."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        """Perform a request, retrying transient failures.

        Raises:
            TranslatorUnavailableError: disabled or unreachable worker.
            UpstreamError: the worker answered with a client/server error.
        """
        if not self.enabled:
            raise TranslatorUnavailableError(
                "Translation is disabled (MANGAFLOW_TRANSLATOR_ENABLED=false)"
            )
        client = self._get_client()
        attempts = 1 + max(0, int(self.settings.translator_retries))
        request_timeout = timeout or self.settings.translator_timeout
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(attempts),
                wait=wait_exponential(multiplier=0.3, max=2.0),
                retry=retry_if_exception_type(
                    (httpx.TransportError, httpx.TimeoutException, _TransientUpstream)
                ),
                reraise=True,
            ):
                with attempt:
                    response = await client.request(
                        method,
                        path,
                        json=json_body,
                        timeout=request_timeout,
                    )
                    if response.status_code >= 500:
                        raise _TransientUpstream(response.status_code)
                    return response
        except _TransientUpstream as exc:
            raise UpstreamError(
                f"Translation worker failed with HTTP {exc.status_code}"
            ) from exc
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            logger.warning("translation worker unreachable: %s", type(exc).__name__)
            raise TranslatorUnavailableError(
                "Translation worker is unreachable at "
                f"{self.settings.translator_url} ({type(exc).__name__})"
            ) from exc
        raise TranslatorUnavailableError("Translation worker did not answer")  # pragma: no cover

    # ------------------------------------------------------------------ api
    async def health(self) -> dict[str, Any] | None:
        """Worker ``GET /health`` payload, or ``None`` when unreachable/disabled."""
        if not self.enabled:
            return None
        try:
            client = self._get_client()
            response = await client.get(
                "/health", timeout=self.settings.translator_health_timeout
            )
        except (httpx.HTTPError, OSError):
            return None
        if response.status_code >= 400:
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    async def reachable(self) -> bool:
        """True when the worker answers ``GET /health`` with 2xx."""
        return await self.health() is not None

    async def translate_page(
        self,
        *,
        image_url: str | None = None,
        image_base64: str | None = None,
        source_lang: str | None = None,
        target_lang: str = "ru",
        engine: str | None = None,
        render: bool = True,
        force: bool = False,
        ocr_only: bool = False,
    ) -> TranslatedPage:
        """Translate one page through the worker."""
        body: dict[str, Any] = {
            "image_url": image_url,
            "image_base64": image_base64,
            "source_lang": source_lang or "auto",
            "target_lang": target_lang or "ru",
            "engine": engine,
            "render": render,
            "force": force,
            "ocr_only": ocr_only,
        }
        response = await self._request("POST", "/translate-page", json_body=body)
        if response.status_code >= 400:
            raise UpstreamError(
                f"Translation worker rejected the page (HTTP {response.status_code})"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("Translation worker returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise UpstreamError("Translation worker returned an unexpected payload")
        return TranslatedPage.from_payload(payload)

    async def translate_text(
        self,
        texts: list[str],
        *,
        source_lang: str | None = None,
        target_lang: str = "ru",
        engine: str | None = None,
    ) -> TranslatedText:
        """Translate plain strings through the worker."""
        body = {
            "texts": texts,
            "source_lang": source_lang or "auto",
            "target_lang": target_lang or "ru",
            "engine": engine,
        }
        response = await self._request("POST", "/translate-text", json_body=body)
        if response.status_code >= 400:
            raise UpstreamError(
                f"Translation worker rejected the text batch (HTTP {response.status_code})"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("Translation worker returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise UpstreamError("Translation worker returned an unexpected payload")
        return TranslatedText(
            translations=[str(item) for item in payload.get("translations") or []],
            engine=payload.get("engine"),
            cached=[bool(item) for item in payload.get("cached") or []],
        )

    async def cache_stats(self) -> dict[str, Any]:
        """Worker ``GET /cache/stats`` (empty dict when unavailable)."""
        try:
            response = await self._request("GET", "/cache/stats")
        except (TranslatorUnavailableError, UpstreamError):
            return {}
        if response.status_code >= 400:
            return {}
        try:
            payload = response.json()
        except ValueError:
            return {}
        return payload if isinstance(payload, dict) else {}

    async def clear_remote_cache(self) -> int:
        """Worker ``DELETE /cache``; returns the number of cleared entries."""
        try:
            response = await self._request("DELETE", "/cache")
        except (TranslatorUnavailableError, UpstreamError):
            return 0
        if response.status_code >= 400:
            return 0
        try:
            payload = response.json()
        except ValueError:
            return 0
        try:
            return int(payload.get("cleared", 0))
        except (AttributeError, TypeError, ValueError):
            return 0
