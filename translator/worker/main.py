"""FastAPI application for the MangaFlow translation worker (port 8100).

Endpoints, field names and env vars follow ``docs/API.md``:

* ``GET  /health``           -- status, device, model availability, engines, fonts
* ``POST /translate-page``   -- JSON **or** ``multipart/form-data`` (field ``file``)
* ``POST /translate-text``   -- batch text translation
* ``GET  /cache/stats``      -- ``{"entries": n, "bytes": n}``
* ``DELETE /cache``          -- ``{"cleared": n}`` (optional ``older_than_days``)
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile as StarletteUploadFile

from . import languages
from .cache import DiskCache
from .config import ENGINE_NAMES, VERSION, Settings, get_settings, setup_logging
from .imaging import ImageError, bytes_to_base64, image_from_payload
from .pipeline import EngineNotConfigured, PageResult, translate_page, translate_texts
from .schemas import (
    BlockModel,
    CacheClearResponse,
    CacheStatsResponse,
    HealthResponse,
    ModelsInfo,
    TranslatePageRequest,
    TranslatePageResponse,
    TranslateTextRequest,
    TranslateTextResponse,
)
from .stages import detect, ocr, render, translate

log = logging.getLogger("mangaflow.worker.main")

MAX_TEXTS_PER_REQUEST = 200
BODY_OVERHEAD_BYTES = 2 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging(settings.log_level)
    cache = DiskCache(
        settings.cache_path,
        ttl_seconds=settings.cache_ttl_seconds,
        max_bytes=settings.cache_max_bytes,
        enabled=settings.cache_enabled,
    )
    app.state.settings = settings
    app.state.cache = cache
    app.state.semaphore = asyncio.Semaphore(max(1, settings.max_concurrency))
    app.state.started_at = time.time()
    log.info(
        "worker starting version=%s summary=%s",
        VERSION,
        settings.summary(),
    )
    try:
        yield
    finally:
        log.info("worker stopping cache=%s", cache.counters())


app = FastAPI(
    title="MangaFlow translation worker",
    version=VERSION,
    description="CV + OCR + MT pipeline for manga/manhwa/manhua pages (docs/API.md).",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# middleware / helpers
# ---------------------------------------------------------------------------
@app.middleware("http")
async def _request_logging(request: Request, call_next: Any) -> Any:
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception(
            "http id=%s method=%s path=%s status=500 elapsed_ms=%.1f",
            request_id,
            request.method,
            request.url.path,
            (time.perf_counter() - started) * 1000,
        )
        raise
    response.headers["X-Request-ID"] = request_id
    log.info(
        "http id=%s method=%s path=%s status=%d elapsed_ms=%.1f",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        (time.perf_counter() - started) * 1000,
    )
    return response


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _cache(request: Request) -> DiskCache:
    return request.app.state.cache


def require_token(request: Request) -> None:
    """Optional ``Authorization: Bearer <token>`` (anonymous when unset)."""
    token = _settings(request).worker_token
    if not token:
        return
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or value.strip() != token:
        raise HTTPException(status_code=401, detail="invalid or missing bearer token")


def _check_body_size(request: Request) -> None:
    settings = _settings(request)
    raw = request.headers.get("content-length")
    if not raw:
        return
    try:
        length = int(raw)
    except ValueError:
        return
    limit = settings.max_upload_bytes + BODY_OVERHEAD_BYTES
    if length > limit:
        raise HTTPException(
            status_code=400,
            detail=f"payload too large: {length} bytes exceeds the {limit} byte limit "
            f"(MANGAFLOW_MAX_UPLOAD_BYTES={settings.max_upload_bytes})",
        )


def _validate_target_lang(value: str, settings: Settings) -> str:
    target = languages.normalize_lang(value, default="")
    allowed = settings.target_langs
    if not target or (allowed and target not in allowed):
        raise HTTPException(
            status_code=400,
            detail=f"unsupported target language: {value!r}; supported: {', '.join(allowed)}",
        )
    return target


def _validate_engine(value: str | None, settings: Settings) -> str:
    name = translate.normalize_engine(value or settings.mt_engine)
    if name not in ENGINE_NAMES:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported engine: {value!r}; supported: {', '.join(ENGINE_NAMES)}",
        )
    return name


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


async def _read_page_request(request: Request) -> tuple[TranslatePageRequest, bytes | None]:
    """Parse the dual JSON / multipart body of ``POST /translate-page``."""
    content_type = (request.headers.get("content-type") or "").lower()
    if content_type.startswith("multipart/form-data"):
        try:
            form = await request.form()
        except Exception as exc:  # python-multipart missing or malformed
            raise HTTPException(
                status_code=400,
                detail=f"could not parse multipart form: {type(exc).__name__}: {exc} (is python-multipart installed?)",
            ) from exc
        upload = form.get("file")
        raw: bytes | None = None
        if isinstance(upload, UploadFile | StarletteUploadFile):
            raw = await upload.read()
            if not raw:
                raw = None
        elif upload is not None:
            raise HTTPException(status_code=400, detail="multipart field 'file' must be a file upload")
        fields = {key: value for key, value in form.multi_items() if isinstance(value, str)}
        payload = _parse_page_payload(
            {
                "image_url": fields.get("image_url"),
                "image_base64": fields.get("image_base64"),
                "source_lang": fields.get("source_lang", "auto"),
                "target_lang": fields.get("target_lang", "ru"),
                "engine": fields.get("engine"),
                "render": _as_bool(fields.get("render"), True),
                "force": _as_bool(fields.get("force"), False),
                "ocr_only": _as_bool(fields.get("ocr_only"), False),
                "render_mode": fields.get("render_mode"),
                "inpaint_mode": fields.get("inpaint_mode"),
                "glossary": _parse_glossary_field(fields.get("glossary")),
                "context": fields.get("context"),
                "title_id": fields.get("title_id"),
            }
        )
        return payload, raw

    body: Any
    if content_type.startswith("application/json"):
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"malformed JSON body: {exc}") from exc
    else:
        # Be forgiving: try JSON anyway (many clients omit the content type).
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail="body must be JSON or multipart/form-data (field 'file')",
            ) from exc

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON body must be an object")
    return _parse_page_payload(body), None


def _parse_page_payload(data: dict[str, Any]) -> TranslatePageRequest:
    """Validate a page request, surfacing errors as FastAPI's 422 body."""
    try:
        return TranslatePageRequest.model_validate(data)
    except Exception as exc:  # pydantic ValidationError -> FastAPI 422 shape
        errors = getattr(exc, "errors", lambda: [])()
        raise RequestValidationError(errors) from exc


def _parse_glossary_field(value: Any) -> Any:
    """Multipart carries the glossary as a JSON string (or nothing at all)."""
    if value is None or not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.startswith("{") or text.startswith("["):
        try:
            return json.loads(text)
        except ValueError:
            log.warning("multipart field 'glossary' is not valid JSON; ignored")
            return None
    return text


async def _run_page(
    request: Request,
    payload: TranslatePageRequest,
    raw: bytes | None,
) -> PageResult:
    settings = _settings(request)
    target = _validate_target_lang(payload.target_lang, settings)
    _validate_engine(payload.engine, settings)
    try:
        image_bytes, _image = image_from_payload(
            image_url=payload.image_url,
            image_base64=payload.image_base64,
            raw=raw,
            timeout=settings.image_fetch_timeout,
            max_bytes=settings.max_upload_bytes,
            allow_private=settings.allow_private_image_hosts,
            user_agent=settings.user_agent,
        )
    except ImageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    semaphore: asyncio.Semaphore = request.app.state.semaphore
    async with semaphore:
        try:
            return await translate_page(
                image_bytes,
                settings=settings,
                cache=_cache(request),
                source_lang=payload.source_lang,
                target_lang=target,
                engine=payload.engine,
                render_flag=payload.render,
                ocr_only=payload.ocr_only,
                force=payload.force,
                render_mode=payload.render_mode,
                glossary=payload.glossary,
                context=payload.context,
                title_id=payload.title_id,
                inpaint_mode=payload.inpaint_mode,
            )
        except EngineNotConfigured as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ImageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# health
# ---------------------------------------------------------------------------
GOLDEN_SUMMARY_KEYS = ("generated_at", "pages", "mock", "metrics", "thresholds", "passed", "notes")


def golden_summary(settings: Settings) -> dict[str, Any] | None:
    """Compact view of the last golden run (``None`` when it never ran here)."""
    path = settings.golden_report_file
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("golden report unreadable path=%s err=%s", path, exc)
        return None
    if not isinstance(data, dict):
        return None
    summary = {key: data.get(key) for key in GOLDEN_SUMMARY_KEYS if key in data}
    summary["report"] = str(path)
    return summary


@app.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    settings = _settings(request)
    availability = ocr.backend_availability()
    return HealthResponse(
        status="ok",
        version=VERSION,
        device=detect.resolve_device(settings.device),
        models=ModelsInfo(
            detector=detect.detector_model_available(settings.detector_weights_file),
            ocr_ja=availability["ocr_ja"],
            ocr_cjk=availability["ocr_cjk"],
        ),
        engines=translate.engine_names(),
        fonts=render.list_available_fonts(),
        golden=golden_summary(settings),
    )


@app.get("/golden/report")
async def golden_report(request: Request) -> JSONResponse:
    """The full ``golden/report.json`` of the last ``python -m worker.golden`` run."""
    require_token(request)
    settings = _settings(request)
    path = settings.golden_report_file
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail=(
                f"no golden report at {path}; run "
                "'python -m worker.golden --report golden/report.json' first"
            ),
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=f"golden report unreadable: {exc}") from exc
    return JSONResponse(content=data)


# ---------------------------------------------------------------------------
# translate-page
# ---------------------------------------------------------------------------
@app.post("/translate-page")
async def translate_page_endpoint(request: Request) -> JSONResponse:
    require_token(request)
    _check_body_size(request)
    payload, raw = await _read_page_request(request)
    result = await _run_page(request, payload, raw)

    response = TranslatePageResponse(
        page_hash=result.page_hash,
        width=result.width,
        height=result.height,
        source_lang=result.source_lang,
        target_lang=result.target_lang,
        engine=result.engine,
        cached=result.cached,
        elapsed_ms=result.elapsed_ms,
        blocks=[BlockModel(**item) for item in result.blocks_api()],
        image_base64=(
            bytes_to_base64(result.image_png) if result.image_png is not None and not payload.ocr_only else None
        ),
        image_mime=result.image_mime,
        warnings=result.warnings,
    )
    log.info(
        "translate-page page_hash=%s blocks=%d cached=%s elapsed_ms=%d detector=%s ocr=%s engine=%s",
        result.page_hash[:12],
        len(result.blocks),
        result.cached,
        result.elapsed_ms,
        result.detector,
        result.ocr_backend,
        result.engine,
    )
    return JSONResponse(content=response.contract_dict(ocr_only=payload.ocr_only))


# ---------------------------------------------------------------------------
# translate-text
# ---------------------------------------------------------------------------
@app.post("/translate-text", response_model=TranslateTextResponse)
async def translate_text_endpoint(request: Request, body: TranslateTextRequest) -> TranslateTextResponse:
    require_token(request)
    settings = _settings(request)
    if not body.texts:
        raise HTTPException(status_code=400, detail="no texts provided: 'texts' must be a non-empty array")
    if len(body.texts) > MAX_TEXTS_PER_REQUEST:
        raise HTTPException(
            status_code=400,
            detail=f"too many texts: {len(body.texts)} exceeds the {MAX_TEXTS_PER_REQUEST} limit",
        )
    target = _validate_target_lang(body.target_lang, settings)
    _validate_engine(body.engine, settings)

    semaphore: asyncio.Semaphore = request.app.state.semaphore
    async with semaphore:
        try:
            result = await translate_texts(
                body.texts,
                settings=settings,
                engine=body.engine,
                source_lang=body.source_lang,
                target_lang=target,
                glossary=body.glossary,
                context=body.context,
                title_id=body.title_id,
            )
        except EngineNotConfigured as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    for warning in result.warnings:
        log.info("translate-text warning: %s", warning)
    return TranslateTextResponse(
        translations=result.translations,
        engine=result.engine,
        cached=result.cached,
    )


# ---------------------------------------------------------------------------
# cache
# ---------------------------------------------------------------------------
@app.get("/cache/stats", response_model=CacheStatsResponse)
async def cache_stats(request: Request) -> CacheStatsResponse:
    require_token(request)
    cache = _cache(request)
    counters = cache.counters()
    log.info("cache stats %s", counters)
    return CacheStatsResponse(**cache.stats())


@app.delete("/cache", response_model=CacheClearResponse)
async def cache_clear(
    request: Request,
    older_than_days: float | None = Query(default=None, ge=0, description="only delete entries older than N days"),
) -> CacheClearResponse:
    require_token(request)
    result = _cache(request).clear(older_than_days)
    return CacheClearResponse(**result)
